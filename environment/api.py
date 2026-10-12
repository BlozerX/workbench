import argparse
from typing import Annotated

import uvicorn
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse

from environment.store import isolated_schema
from environment.tools import RefundRequest, ToolSession, tool_schemas
from tasks.catalog import load_tasks


def create_app(session):
    app = FastAPI(title="WorkBench tools", version="2.0.0")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/tools")
    def tools():
        return tool_schemas()

    @app.post("/tools/{name}")
    def invoke(name: str, arguments: dict):
        return session.invoke(name, arguments)

    @app.post("/payments/{payment_id}/refunds")
    def refund(payment_id: str, request: RefundRequest,
               idempotency_key: Annotated[str, Header(min_length=1, max_length=80)]):
        result = session.invoke("issue_refund", {
            "payment_id": payment_id, "idempotency_key": idempotency_key, **request.model_dump(),
        })
        codes = {"idempotency_conflict": 409, "permission_denied": 403, "not_found": 404,
                 "timeout": 504, "temporary_unavailable": 503, "internal_error": 500}
        return JSONResponse(result, status_code=200 if result["ok"] else codes.get(result["code"], 422))

    return app


def main():
    parser = argparse.ArgumentParser(description="Serve one reset WorkBench scenario.")
    parser.add_argument("--task", default="012", help="Task ID (default: 012)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    tasks = {task.id: task for task in load_tasks()}
    if args.task not in tasks:
        parser.error(f"unknown task {args.task!r}")
    task = tasks[args.task]
    with isolated_schema(task.fixture()) as database:
        uvicorn.run(create_app(ToolSession(database, task.role, task.faults)), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
