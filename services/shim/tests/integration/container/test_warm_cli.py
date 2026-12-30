"""claude-code and antigravity reuse warm processes across tasks in one container."""
import json
import time

import httpx
import pytest

from . import scripting as sc
from .conftest import BASE, TOKEN

pytestmark = pytest.mark.integration

HDR = {"Authorization": f"Bearer {TOKEN}"}


def warm_outcomes(task_id):
    sse = httpx.get(f"{BASE}/tasks/{task_id}/events", headers=HDR, timeout=10)
    events = [json.loads(ln[len("data: "):]) for ln in sse.text.splitlines()
              if ln.startswith("data: ")]
    return [(e["payload"]["outcome"], e["payload"].get("reason")) for e in events
            if e["type"] == "log" and e["payload"].get("op") == "warm_instance"]


def run(client, task_id, driver, *, warm):
    body = sc.task_body(task_id, driver, turns=[{"done": {"success": True, "output": task_id}}])
    body["config"]["hot_spare"] = warm
    assert client.post("/tasks", json=body).status_code == 200
    status = sc.poll_terminal(client, task_id)
    assert status["status"] == "completed", status
    assert status["result"] == task_id
    return warm_outcomes(task_id)


@pytest.mark.parametrize("driver", ["claude-code", "antigravity"])
def test_second_task_claims_the_spare(client, driver):
    assert run(client, f"tsk_warm_{driver}_1", driver, warm=True) == [("miss", "none")]
    time.sleep(2)
    assert run(client, f"tsk_warm_{driver}_2", driver, warm=True) == [("hit", None)]


@pytest.mark.parametrize("driver", ["claude-code", "antigravity"])
def test_warm_off_reports_nothing(client, driver):
    assert run(client, f"tsk_cold_{driver}", driver, warm=False) == []
