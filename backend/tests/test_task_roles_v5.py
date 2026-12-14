"""Role and task integration tests with actual sessions and isolated local data."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from secrets import token_urlsafe

import pytest
from fastapi.testclient import TestClient

from app import auth, main, monitoring

pytestmark = pytest.mark.real_auth
USERS = "/api/auth/users"
TASKS = "/api/operations/tasks"
BASE = {"field_id": 1, "title": "Обойти участок", "action": "Уточнить фазу развития"}
STAFF_PASSWORD = token_urlsafe(24)


def login(name="admin"):
    client = TestClient(main.app)
    response = client.post("/api/auth/login", json={
        "username": name, "password": auth.admin_password() if name == "admin" else STAFF_PASSWORD})
    assert response.status_code == 200
    client.headers["X-Agro-CSRF"] = response.json()["csrf_token"]
    return client


def add(admin, name, role):
    response = admin.post(USERS, json={"username": name, "password": STAFF_PASSWORD, "role": role})
    assert response.status_code == 201
    assert STAFF_PASSWORD not in response.text and "hash" not in response.text
    user = response.json()["user"]
    client = login(name)
    status = client.get("/api/auth/status").json()
    assert status["account_id"] == user["account_id"] and status["role"] == role
    return client, user["account_id"]


@pytest.fixture
def admin(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "USERS_FILE", tmp_path / "viewer_accounts.json")
    monkeypatch.setattr(auth, "PASSWORD_FILE", tmp_path / "admin_access.txt")
    monkeypatch.setattr(auth, "_SESSIONS", {})
    monkeypatch.setenv("AGRORADAR_EXPERT_PORTABLE", "1")
    monkeypatch.setattr(auth, "_FAILED_LOGINS", {})
    for key in ("AGRORADAR_ADMIN_PASSWORD", "AGRORADAR_WIFI_DEMO", "AGRORADAR_SECURE_COOKIES",
                "OPENWEATHER_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return login()


@pytest.mark.parametrize("role", ["agronomist", "manager", "viewer"])
def test_permissions_enforced_even_without_ui(admin, role):
    client, account_id = add(admin, "employee", role)
    assert client.get(TASKS).status_code == 200
    assert client.get("/api/operations/overview").status_code == 200
    assert client.get("/api/reports/v5/farm").status_code == 200
    assert client.get("/api/reports/v5/research").status_code == (200 if role == "manager" else 403)
    for endpoint in (USERS, "/api/admin/backup", "/api/operations/activity", "/api/fields/1/activity"):
        assert client.get(endpoint).status_code == 403
    for method, url in [
        ("POST", USERS), ("DELETE", USERS + "/employee"), ("PUT", USERS + "/employee/role"),
        ("POST", TASKS), ("PUT", TASKS + "/1/assignee"), ("POST", "/api/fields"),
        ("POST", "/api/fields/1/refresh"), ("POST", "/api/operations/monitor/refresh"),
        ("DELETE", "/api/fields/1/observations/note"), ("PUT", "/api/fields/1/archive"),
        ("POST", "/api/fields/1/seasons"), ("DELETE", "/api/fields/1"),
        ("PUT", "/api/fields/1"), ("PUT", "/api/operations/alerts/1"),
    ]:
        assert client.request(method, url, json={"role": "admin"}).status_code == 403, (method, url)
    if role != "agronomist":
        for path in ("/api/inspections", "/api/fields/1/observations", "/api/works", "/api/inspections/1/photos"):
            assert client.post(path, json={}).status_code == 403
        assert client.put(TASKS + "/1", json={"status": "accepted"}).status_code == 403
        assert admin.post(TASKS, json={**BASE, "assignee_id": account_id}).status_code == 422
    else:
        season = admin.post("/api/fields/1/seasons", json={"year": 2026, "crop": "Соя"}).json()["season"]
        url = f"/api/fields/1/seasons/{season['id']}"
        assert client.put(url, json={"growth_stage": "Всходы"}).status_code == 200
        assert client.put(url, json={"growth_stage": "Лист", "crop": "Рис"}).status_code == 403
        assert client.post("/api/fields/1/observations", json={"text": "Всходы"}).status_code == 201
        assert client.post("/api/ai/chat", json={"field_id": 1, "message": "Что проверить?"}).status_code == 200


def test_legacy_user_role_change_keeps_password_and_id_and_revokes_session(admin):
    old_id = "same-immutable-id"
    old = {"id": old_id, **auth._new_verifier(STAFF_PASSWORD)}
    auth.USERS_FILE.write_text(json.dumps({"version": 1, "users": {"agent": old}}), encoding="utf-8")
    before = login("agent")
    assert before.get("/api/auth/status").json()["role"] == "viewer"
    assert admin.delete(USERS + "/admin").status_code == 409
    assert admin.put(USERS + "/admin/role", json={"role": "viewer"}).status_code == 409
    assert admin.put(USERS + "/agent/role", json={"role": "admin"}).status_code == 422
    assert admin.put(USERS + "/agent/role", json={"role": "agronomist"}).status_code == 200
    assert before.get(TASKS).status_code == 401
    assert auth._read_viewers()["agent"] == {**old, "role": "agronomist"}
    after = login("agent").get("/api/auth/status").json()
    assert (after["role"], after["account_id"]) == ("agronomist", old_id)


def test_user_id_survives_reassignment_but_reused_username_does_not_inherit_tasks(admin):
    first, key = add(admin, "same_login", "agronomist")
    today = date.today().isoformat()
    created = admin.post(TASKS, json={**BASE, "assignee_id": key, "assigned_to": "ignored", "due_date": today})
    task = created.json()["task"]
    url = TASKS + f"/{task['id']}"
    assert task["due_today"] and not task["overdue"] and task["assigned_to"] == "same_login"
    assert admin.delete(USERS + "/same_login").status_code == 200
    assert first.get(TASKS).status_code == 401
    other, other_id = add(admin, "same_login", "agronomist")
    assert other_id != key and not other.get(TASKS + "?mine=true").json()["tasks"]
    assert other.put(url, json={"status": "accepted"}).status_code == 403
    assert admin.put(url + "/assignee", json={"assignee_id": other_id}).status_code == 200
    assert other.put(url, json={"status": "accepted"}).status_code == 200
    assert admin.put(url, json={"status": "cancelled"}).status_code == 200
    assert other.put(url, json={"status": "in_progress"}).status_code == 409
    history = other.get(url + "/history").json()["history"]
    assert [row["assignee_id"] for row in history] == [key, other_id, other_id, other_id]
    assert history[2]["actor_id"] == other_id


def test_task_lifecycle_with_season_and_alert_is_atomic(admin):
    worker, key = add(admin, "agro_01", "agronomist")
    other, _ = add(admin, "agro_02", "agronomist")
    season = admin.post("/api/fields/1/seasons", json={"year": 2026, "crop": "Соя"}).json()["season"]
    assert admin.post(TASKS, json={**BASE, "field_id": 2, "season_id": season["id"]}).status_code == 422
    with monitoring.connection() as conn:
        alert = conn.execute("""INSERT INTO alerts(field_id,field_name,factor,title,severity,reason,
            action,source,first_seen,last_seen) VALUES (1,'Демо','frost','Демо','high','Демо',
            'Осмотреть','demo',?,?)""", (monitoring.timestamp(), monitoring.timestamp())).lastrowid
    payload = {**BASE, "alert_id": alert, "priority": "high", "comments": "Пример",
               "assignee_id": key, "due_date": (date.today() - timedelta(days=1)).isoformat()}
    task = admin.post(TASKS, json=payload).json()["task"]
    assert task["season_id"] == season["id"] and task["overdue"]
    assert worker.get(TASKS + "?mine=true").json()["tasks"] == [task]
    url = TASKS + f"/{task['id']}"
    assert other.put(url, json={"status": "accepted"}).status_code == 403
    assert worker.put(url, json={"status": "cancelled"}).status_code == 403
    assert worker.put(url, json={"status": "done", "completion_note": "Сразу"}).status_code == 409
    assert worker.put(url, json={"status": "accepted", "assignee_id": "forged"}).status_code == 422
    assert worker.put(url, json={"status": "accepted"}, headers={"X-Agro-CSRF": ""}).status_code == 403
    for step in ("accepted", "in_progress"):
        assert worker.put(url, json={"status": step}).status_code == 200
    assert worker.put(url, json={"status": "done", "completion_note": " "}).status_code == 422
    # Two tabs completing the same task cannot overwrite an accepted result.
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda note: worker.put(url, json={
            "status": "done", "completion_note": note}), ("А", "Б")))
    assert sorted(response.status_code for response in responses) == [200, 409]
    result = next(response.json()["task"] for response in responses if response.status_code == 200)
    assert result["completed_at"] and not result["overdue"]
    history = admin.get(url + "/history").json()["history"]
    assert [row["status"] for row in history] == ["planned", "accepted", "in_progress", "done"]
    assert history[-1]["completion_note"] == result["completion_note"]
    assert admin.get("/api/operations/alerts").json()["alerts"][0]["status"] == "open"


def test_v4_task_migrates_without_inferred_username_or_dates(admin):
    worker, _ = add(admin, "agro_01", "agronomist")
    with monitoring.connection() as conn:
        conn.execute("""CREATE TABLE field_tasks(id INTEGER PRIMARY KEY, field_id INTEGER,
            field_name TEXT,title TEXT,action TEXT,status TEXT,assigned_to TEXT,due_date TEXT,
            alert_id INTEGER,created_at TEXT,updated_at TEXT,created_by TEXT,completed_at TEXT,
            completion_note TEXT)""")
        conn.execute("""INSERT INTO field_tasks VALUES(91,1,'Демо','Задача','Осмотр','planned',
            'agro_01',NULL,NULL,'2025-01-01','2025-01-01','admin',NULL,'')""")
    for _ in range(2):
        task = worker.get(TASKS).json()["tasks"][0]
        assert task["assigned_to"] == "agro_01" and task["assignee_id"] is None
        assert task["season_id"] is task["priority"] is task["work_type"] is None
    assert not worker.get(TASKS + "?mine=true").json()["tasks"]
    assert worker.put(TASKS + "/91", json={"status": "accepted"}).status_code == 403
    history = admin.get(TASKS + "/91/history").json()["history"]
    assert len(history) == 1 and history[0]["event"] == "legacy" and history[0]["actor"] is None


def test_staff_access_denied_on_corrupt_store_with_no_overwrite(admin):
    worker, _ = add(admin, "agent", "agronomist")
    auth.USERS_FILE.write_text("{", encoding="utf-8")
    denied = worker.get(TASKS)
    assert denied.status_code == 500 and "повреждён" in denied.json()["detail"]
    assert admin.delete(USERS + "/agent").status_code == 500
    assert auth.USERS_FILE.read_text(encoding="utf-8") == "{"


def test_archived_task_visible_for_audit_but_no_new_assignment(admin):
    _, key = add(admin, "field_staff", "agronomist")
    task = admin.post(TASKS, json=BASE).json()["task"]
    assert admin.put("/api/fields/1/archive", json={"archived": True}).status_code == 200
    assert admin.get(TASKS + "?field_id=1").json()["tasks"][0]["field_archived"]
    url = TASKS + f"/{task['id']}"
    assert admin.put(url + "/assignee", json={"assignee_id": key}).status_code == 409
    assert admin.put(url, json={"status": "cancelled"}).status_code == 200
