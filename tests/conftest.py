from contextlib import ExitStack

import pytest

from environment.store import connect, isolated_schema, snapshot
from environment.tools import ToolSession
from tasks.catalog import load_tasks

TASKS = {task.id: task for task in load_tasks()}


@pytest.fixture
def case():
    with ExitStack() as stack:
        def create(task_id, modify=None, faults=None):
            task = TASKS[task_id]
            fixture = task.fixture()
            if modify:
                modify(fixture)
            database = stack.enter_context(isolated_schema(fixture))
            with connect(database) as db:
                starting = snapshot(db)
            return task, ToolSession(database, task.role, task.faults if faults is None else faults), starting
        yield create
