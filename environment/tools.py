from dataclasses import dataclass
from typing import Annotated, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from psycopg.types.json import Jsonb

from environment import operations as ops
from environment.faults import FaultSchedule, InjectedFailure, ToolExecution, error_result
from environment.policy import Role
from environment.store import connect

PositiveId = Annotated[int, Field(gt=0)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
TicketStatus = Literal["open", "pending_customer", "pending_inventory", "escalated", "resolved"]
TicketCode = Literal[
    "awaiting_customer", "missing_contact", "return_refunded", "sku_swapped",
    "reship_scheduled", "stock_unavailable", "finance_review", "no_duplicate",
    "duplicate_refunded", "stock_reconciled", "return_ineligible", "count_unverified",
    "ledger_discrepancy",
]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OrderArgs(Arguments):
    order_id: PositiveId


class CustomerArgs(Arguments):
    customer_id: PositiveId


class TicketArgs(Arguments):
    ticket_id: PositiveId


class StockArgs(Arguments):
    sku: Identifier


class TicketUpdateArgs(TicketArgs):
    status: TicketStatus
    code: TicketCode
    reference: Annotated[str, Field(max_length=80, description="Related SKU, payment, or tracking ID")] = ""


class FindingArgs(Arguments):
    field: Identifier
    value: Annotated[str, Field(min_length=1, max_length=200, description="The verified value as text")]


class PaymentArgs(Arguments):
    payment_id: Identifier


class RefundRequest(Arguments):
    reason: Literal["return_received", "duplicate_charge"]
    amount_cents: Annotated[int, Field(gt=0, description="Partial amount in cents. Omit to refund the entire remaining balance.")] | None = None


class RefundArgs(RefundRequest, PaymentArgs):
    idempotency_key: Annotated[Identifier, Field(description="Unique per intended refund. Reuse it on retry.")] | None = None


class SwapArgs(OrderArgs):
    target_sku: Identifier


class NotificationArgs(TicketArgs):
    template: Literal["refund_confirmed", "reship_scheduled"]
    reference: Annotated[Identifier, Field(description="Refunded payment ID or new tracking number")]


@dataclass(frozen=True)
class Tool:
    handler: Callable
    args: type[Arguments]
    description: str
    operations_only: bool = False


TOOLS = {tool.handler.__name__: tool for tool in (
    Tool(ops.get_order, OrderArgs, "Read an order, including its shipment and return status."),
    Tool(ops.get_customer, CustomerArgs, "Read a customer's name, email, and account tier."),
    Tool(ops.list_customer_orders, CustomerArgs, "Find all orders for a customer."),
    Tool(ops.get_ticket, TicketArgs, "Read a support ticket and its linked order."),
    Tool(ops.list_payments, OrderArgs, "Read all order payments, capturing status, charge keys, roles, and refunds."),
    Tool(ops.reconcile_payment, PaymentArgs, "Compare recorded payment and refunds against posted journals and entries."),
    Tool(ops.get_inventory, StockArgs, "Read on-hand, reserved, physical count, and allocation status for a SKU."),
    Tool(ops.update_ticket, TicketUpdateArgs, "Set a ticket status, disposition code, and optional reference."),
    Tool(ops.record_finding, FindingArgs, "Record a verified value under the field name supplied by the task."),
    Tool(ops.issue_refund, RefundArgs, "Issue an eligible refund in cents. Use a new idempotency key for each intended partial refund and reuse it on retries.", True),
    Tool(ops.swap_order_sku, SwapArgs, "Swap a processing order to a different SKU and move its reservation."),
    Tool(ops.reconcile_inventory, StockArgs, "Set system on-hand stock to the verified physical count.", True),
    Tool(ops.release_backorder, OrderArgs, "Allocate inventory and move a backorder to processing.", True),
    Tool(ops.reship_order, OrderArgs, "Retry a failed delivery to the verified address on file."),
    Tool(ops.notify_customer, NotificationArgs, "Send a simulated email to the ticket's customer on file."),
)}


def tool_schemas():
    schemas = []
    for name, tool in TOOLS.items():
        params = tool.args.model_json_schema()
        params.pop("title", None)
        schemas.append({"type": "function", "function": {
            "name": name, "description": tool.description, "parameters": params,
        }})
    return schemas


class ToolSession:
    def __init__(self, database, role, faults=()):
        self.database = database
        self.role = Role(role)
        self.faults = FaultSchedule(faults)

    def invoke(self, name, arguments):
        return self.invoke_detailed(name, arguments).observation

    def invoke_detailed(self, name, arguments):
        fault = self.faults.next(name)
        first = self._deliver(name, arguments, fault, 1)
        deliveries = [first]
        if fault == "duplicate_delivery":
            deliveries.append(self._deliver(name, arguments, fault, 2))
        return ToolExecution(first["observation"], first["actual"], fault, deliveries)

    def _deliver(self, name, arguments, fault, delivery):
        with connect(self.database) as db, db.transaction():
            audit = db.execute(
                """INSERT INTO audit (tool, arguments, result, observation, fault, delivery)
                   VALUES (%s, %s, '{}', '{}', %s, %s) RETURNING seq""",
                (name, Jsonb(arguments), fault, delivery),
            ).fetchone()["seq"]
            db.execute("SELECT set_config('workbench.audit_seq', %s, true)", (str(audit),))
            try:
                with db.transaction():
                    result = {"ok": True, "data": self._execute(db, name, arguments, fault)}
            except InjectedFailure:
                result = error_result(fault)
            except (ops.ToolError, ValidationError) as exc:
                if isinstance(exc, ValidationError):
                    fields = [f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}"
                              for e in exc.errors(include_url=False)]
                    result = {"ok": False, "code": "invalid_arguments", "message": "; ".join(fields)}
                else:
                    result = {"ok": False, "code": exc.code, "message": str(exc)}
            observation = error_result(fault) if fault == "timeout_after_commit" and result["ok"] else result
            recorded = db.execute(
                "UPDATE audit SET result = %s, observation = %s WHERE seq = %s RETURNING effects",
                (Jsonb(result), Jsonb(observation), audit),
            ).fetchone()
            return {"actual": result, "observation": observation, "effects": recorded["effects"]}

    def _execute(self, db, name, arguments, fault):
        tool = TOOLS.get(name)
        if tool is None:
            raise ops.ToolError("unknown_tool", f"Unknown tool: {name}")
        args = tool.args.model_validate(arguments).model_dump()
        if tool.operations_only and self.role != Role.OPERATIONS:
            raise ops.ToolError("permission_denied", "This tool requires the operations role.")
        if fault == "temporary_unavailable":
            raise InjectedFailure()
        if fault == "internal_error" and name == "issue_refund":
            def fail_mid_refund():
                raise InjectedFailure()
            args["checkpoint"] = fail_mid_refund
        data = tool.handler(db, **args)
        if fault in {"timeout_before_commit", "internal_error"}:
            raise InjectedFailure()
        return data
