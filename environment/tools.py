from contextlib import closing
from dataclasses import dataclass
from typing import Annotated, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from environment import operations as ops
from environment.policy import Role
from environment.store import changes, connect, encode, snapshot, transaction

PositiveId = Annotated[int, Field(gt=0)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
TicketStatus = Literal["open", "pending_customer", "pending_inventory", "escalated", "resolved"]
TicketCode = Literal[
    "awaiting_customer", "missing_contact", "return_refunded", "sku_swapped",
    "reship_scheduled", "stock_unavailable", "finance_review", "no_duplicate",
    "duplicate_refunded", "stock_reconciled", "return_ineligible", "count_unverified",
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


class RefundArgs(Arguments):
    payment_id: Identifier
    reason: Literal["return_received", "duplicate_charge"]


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
    writes: tuple[str, ...] = ()
    operations_only: bool = False


TOOLS = {tool.handler.__name__: tool for tool in (
    Tool(ops.get_order, OrderArgs, "Read an order, including its shipment and return status."),
    Tool(ops.get_customer, CustomerArgs, "Read a customer's name, email, and account tier."),
    Tool(ops.list_customer_orders, CustomerArgs, "Find all orders for a customer."),
    Tool(ops.get_ticket, TicketArgs, "Read a support ticket and its linked order."),
    Tool(ops.list_payments, OrderArgs, "Read all order payments, capturing status, charge keys, roles, and refunds."),
    Tool(ops.get_inventory, StockArgs, "Read on-hand, reserved, physical count, and allocation status for a SKU."),
    Tool(ops.update_ticket, TicketUpdateArgs, "Set a ticket status, disposition code, and optional reference.", ("tickets",)),
    Tool(ops.record_finding, FindingArgs, "Record a verified value under the field name supplied by the task.", ("findings",)),
    Tool(ops.issue_refund, RefundArgs, "Refund the entire eligible captured payment in the simulator.", ("refunds",), True),
    Tool(ops.swap_order_sku, SwapArgs, "Swap a processing order to a different SKU and move its reservation.", ("orders", "inventory")),
    Tool(ops.reconcile_inventory, StockArgs, "Set system on-hand stock to the verified physical count.", ("inventory",), True),
    Tool(ops.release_backorder, OrderArgs, "Allocate inventory and move a backorder to processing.", ("orders", "inventory"), True),
    Tool(ops.reship_order, OrderArgs, "Retry a failed delivery to the verified address on file.", ("orders",)),
    Tool(ops.notify_customer, NotificationArgs, "Send a simulated email to the ticket's customer on file.", ("notifications",)),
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
    def __init__(self, db_path, role):
        self.db_path = db_path
        self.role = Role(role)

    def invoke(self, name, arguments):
        # Outer transaction serializes validation, business writes, and the audit entry.
        with closing(connect(self.db_path)) as db, transaction(db):
            db.execute("SAVEPOINT tool_action")
            effects = []
            try:
                tool = TOOLS.get(name)
                if tool is None:
                    raise ops.ToolError("unknown_tool", f"Unknown tool: {name}")
                args = tool.args.model_validate(arguments).model_dump()
                if tool.operations_only and self.role != Role.OPERATIONS:
                    raise ops.ToolError("permission_denied", "This tool requires the operations role.")
                before = snapshot(db, tool.writes)
                data = tool.handler(db, **args)
                effects = list(changes(before, snapshot(db, tool.writes)))
                result = {"ok": True, "data": data}
            except (ops.ToolError, ValidationError) as exc:
                db.execute("ROLLBACK TO tool_action")
                if isinstance(exc, ValidationError):
                    fields = [f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}"
                              for e in exc.errors(include_url=False)]
                    result = {"ok": False, "code": "invalid_arguments", "message": "; ".join(fields)}
                else:
                    result = {"ok": False, "code": exc.code, "message": str(exc)}
            db.execute("RELEASE tool_action")
            db.execute(
                "INSERT INTO audit (tool, arguments, result, effects) VALUES (?, ?, ?, ?)",
                (name, encode(arguments), encode(result), encode(effects)),
            )
            return result
