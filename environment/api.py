import argparse
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from environment.store import reset
from environment.tools import ToolSession, tool_schemas
from tasks.catalog import load_tasks


def create_app(session):
    app = FastAPI(title="WorkBench tools", version="1.0.0")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/tools")
    def tools():
        return tool_schemas()

    @app.post("/tools/{name}")
    def invoke(name: str, arguments: dict):
        return session.invoke(name, arguments)

    return app


def main():
    parser = argparse.ArgumentParser(description="Serve one reset WorkBench scenario.")
    parser.add_argument("--task", default="012", help="Task ID (default: 012)")
    parser.add_argument("--database", type=Path, default=Path("workbench.sqlite"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    tasks = {task.id: task for task in load_tasks()}
    if args.task not in tasks:
        parser.error(f"unknown task {args.task!r}")
    if args.database.exists():
        parser.error("choose a new database path or move the existing file before starting")
    args.database.parent.mkdir(parents=True, exist_ok=True)
    task = tasks[args.task]
    reset(args.database, task.fixture())
    uvicorn.run(create_app(ToolSession(args.database, task.role)), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
