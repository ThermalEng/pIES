"""Read and solve the shipped demo over HTTP on the disposable ops stack."""

import json
import sys
import time
from pathlib import Path

import httpx

PASSWORD = "Pies-Ops-2026!"
STATE = Path("/probe/reference.json")


def login(client, password):
    response = client.post("/api/auth/login", json={"username": "admin", "password": password})
    client.headers["Authorization"] = "Bearer " + response.raise_for_status().json()["token"]


def import_demo(client):
    filename = "campus-heat-pump.zip"
    data = client.get(f"/examples/{filename}").raise_for_status().content
    proposal = client.post(
        "/api/projects/import", files={"file": (filename, data, "application/zip")}
    ).raise_for_status().json()["proposal"]
    path = f"/api/projects/import/{proposal['id']}/confirm"
    return client.post(path, json={}).raise_for_status().json()["project"]["id"]


def solve(client, project):
    path = f"/api/projects/{project}"
    config = client.get(path + "/config").raise_for_status().json()
    payload = {
        "task_type": "calc",
        "config": {"config_revision": config["revision"]},
        "evaluation": {
            "evaluation_years": 1, "construction_period": 0, "operation_years": 1,
            "discount_rate": 0.08, "construction_payments": [{"t": 0, "ratio": 1}],
        },
    }
    task = client.post(path + "/tasks", json=payload).raise_for_status().json()["task"]
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        task = client.get(f"{path}/tasks/{task['id']}").raise_for_status().json()["task"]
        if task["status"] == "completed":
            return task["id"]
        assert task["status"] not in ("cancelled", "failed"), task.get("error")
        time.sleep(1)
    raise AssertionError(f"Task {task['id']} timed out")


def sealed(client, project, task):
    path = f"/api/projects/{project}/tasks/{task}"
    inputs = client.get(path + "/inputs").raise_for_status().json()["inputs"]
    result = client.get(path + "/result").raise_for_status().json()["result"]
    assert inputs and result["solver_summary"]["has_feasible_solution"]
    assert result["evidence"]["status"] == "complete"
    field = result["hourly_refs"][0]["fields"][0]
    rows = client.get(path + "/result/hourly", params={"field": field, "limit": 3})
    values = rows.raise_for_status().json()["values"]
    assert len(values) == 3
    return {"inputs": inputs, "evidence": result["evidence"], "summary": result["solver_summary"],
            "hourly": values}


def main(client, phase):
    if phase == "seed":
        initial = "pies-admin-initial"
        login(client, initial)
        client.post("/api/auth/change-password", json={
            "old_password": initial, "new_password": PASSWORD,
        }).raise_for_status()
    login(client, PASSWORD)
    health = client.get("/api/admin/health").raise_for_status().json()
    migrations = health["migrations"]
    assert migrations["latest_version"] == migrations["applied_versions"][-1]
    assert migrations["applied_count"] == len(migrations["applied_versions"])
    assert migrations["pending_versions"] == migrations["unknown_versions"] == []
    suite = health["official_suite"]
    assert suite["in_sync"] and suite["synced_pies_version"] == health["version"]
    assert suite["disabled_official_ids"] == suite["incompatible_artifacts"] == []
    if phase == "seed":
        project = import_demo(client)
        task = solve(client, project)
        STATE.write_text(json.dumps({
            "project": project, "task": task, "sealed": sealed(client, project, task),
        }))
    saved = json.loads(STATE.read_text())
    project, task = saved["project"], saved["task"]
    if phase == "mutate":
        assert import_demo(client) != project
    projects = client.get("/api/projects").raise_for_status().json()["projects"]
    assert len(projects) == (2 if phase in ("mutate", "failed") else 1)
    assert project in {p["id"] for p in projects}
    assert sealed(client, project, task) == saved["sealed"]
    if phase == "rollback":
        fresh = solve(client, project)
        assert fresh != task
        assert sealed(client, project, fresh)["evidence"]["id"] != saved["sealed"]["evidence"]["id"]
        print(f"New solve after rollback completed, task {fresh}")
    print(f"{phase} passed: project {project}, task {task}, sealed inputs, evidence and hourly data")


if __name__ == "__main__":
    with httpx.Client(base_url="http://web", timeout=60, trust_env=False) as api:
        main(api, sys.argv[1])
