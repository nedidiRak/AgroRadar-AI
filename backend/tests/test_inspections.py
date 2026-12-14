"""Field workflow v5. All data, accounts and photos are temporary."""
import io
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import auth, field_store, main, monitoring


VISIT = "/api/inspections"
WORKS = "/api/works"
DRAFT = {"field_id": 1, "client_id": "draft-phone-001", "kind": "frost",
         "observed_at": "2026-03-30T00:05:00+03:00", "status": "draft"}


def _image(fmt="JPEG"):
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90° for display.
    exif[270] = "private-location"
    output = io.BytesIO()
    Image.new("RGB", (2400, 1200), "blue").save(output, fmt, exif=exif)
    return output.getvalue()


def _upload(client, path, data, key="photo-01", description="У кромки поля"):
    return client.post(path + "/photos",
                       files={"file": ("../../unsafe.jpg", data, "image/jpeg")},
                       data={"client_id": key, "description": description})


def _alert(field_id=1):
    with monitoring.connection() as conn:
        return conn.execute("""
            INSERT INTO alerts(field_id,field_name,factor,title,severity,reason,action,source,first_seen,last_seen)
            VALUES(?, 'Демо', 'frost', 'Заморозки', 'high', 'пример', 'осмотреть', 'demo', ?, ?)
        """, (field_id, monitoring.timestamp(), monitoring.timestamp())).lastrowid


def test_retries_versions_and_history_filters():
    client = TestClient(main.app)
    # Concurrent requests from reopened tabs must return a single row.
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _: client.post(VISIT, json=DRAFT), range(6)))
    assert all(r.status_code == 201 for r in replies)
    assert {r.json()["inspection"]["id"] for r in replies} == {1}
    url = VISIT + "/1"
    assert client.post(VISIT, json={**DRAFT, "comment": "замена"}).status_code == 409
    updated = {**DRAFT, "version": 1, "comment": "Повторить обход", "follow_up": True,
               "temperature_damage": "Не обследовалось", "affected_ha": 0.3}
    assert client.put(url, json=updated).json()["inspection"]["version"] == 2
    assert client.put(url, json={**updated, "comment": "другое"}).status_code == 409
    done = {**updated, "version": 2, "status": "completed"}
    completed = client.put(url, json=done).json()["inspection"]
    assert completed["follow_up"] is True and completed["version"] == 3
    assert completed["temperature_damage"] == "Не обследовалось" and not completed["disease"]
    assert client.put(url, json=done).json()["inspection"] == completed
    assert client.post(VISIT, json=DRAFT).json()["inspection"] == completed
    assert client.put(url, json={**done, "version": 3, "comment": "исправить"}).status_code == 409
    assert client.post(VISIT, json={**DRAFT, "kind": "rain", "client_id": "phone-002"}).status_code == 201
    assert client.get(VISIT + "?limit=1").json()["has_more"] is True
    assert client.get(VISIT + "?offset=1&limit=1").json()["inspections"] == [completed]
    filters = "?field_id=1&kind=frost&date_from=2026-03-30&date_to=2026-03-30"
    assert client.get(VISIT + filters).json()["inspections"] == [completed]
    assert not client.get(VISIT + "?date_to=2026-03-29").json()["inspections"]
    assert client.get(VISIT + "?date_from=2026-09-10&date_to=2026-01-03").status_code == 422


@pytest.mark.parametrize("bad", [
    {"author": "другой"}, {"affected_ha": -1}, {"affected_ha": 9999}, {"kind": "diagnosis"},
    {"task_id": 123}, {"season_id": 902}, {"observed_at": "2026-02-31T12:23"},
    {"status": "deleted"}, {"client_id": "bad id!"}, {"comment": "я" * 3001},
])
def test_bad_visit_rejected(bad):
    assert TestClient(main.app).post(VISIT, json={**DRAFT, **bad}).status_code == 422


def test_field_season_work_and_alert_integrity():
    client = TestClient(main.app)
    season = client.post("/api/fields/1/seasons", json={"year": 2026, "crop": "Пшеница"}).json()["season"]
    work = {"field_id": 1, "season_id": season["id"], "kind": "sowing", "worked_on": "2026-04-04",
            "area_ha": 4.5, "comment": "Первая очередь", "result": "Готово", "resources": "Семена"}
    saved = client.post(WORKS, json=work).json()["work"]
    assert saved["responsible"] == saved["author"] == "admin"
    assert client.get(WORKS + "?kind=sowing&field_id=1").json()["works"] == [saved]
    assert client.get(WORKS + "?date_from=2026-05-01").json()["works"] == []
    for bad in [{"field_id": 2}, {"worked_on": "вчера"}, {"kind": "wrong"}, {"area_ha": -0.5}]:
        assert client.post(WORKS, json={**work, **bad}).status_code == 422
    foreign_alert = _alert(field_id=2)
    assert client.post(VISIT, json={**DRAFT, "alert_id": foreign_alert}).status_code == 422
    assert client.post(VISIT, json={**DRAFT, "field_id": 2, "season_id": season["id"]}).status_code == 422
    assert client.put("/api/fields/1/archive", json={"archived": True}).status_code == 200
    assert client.post(WORKS, json=work).status_code == 409
    assert client.post(VISIT, json=DRAFT).status_code == 409
    assert client.get(WORKS).json()["works"] == [saved]


def test_safe_photo_upload_and_snapshot(tmp_path):
    client = TestClient(main.app)
    row = client.post(VISIT, json=DRAFT).json()["inspection"]
    url = VISIT + f"/{row['id']}"
    data = _image()
    saved = _upload(client, url, data).json()["photo"]
    assert saved["description"] == "У кромки поля" and "filename" not in saved
    assert _upload(client, url, data).json()["photo"] == saved
    assert _upload(client, url, data, description="другое").status_code == 409
    assert client.get(url).json()["inspection"]["photos"] == [saved]
    client.post(VISIT, json={**DRAFT, "client_id": "unpictured"})
    query = VISIT + "?with_photos=true&limit=1"
    assert client.get(query).json()["inspections"][0]["id"] == row["id"]
    content = client.get(saved["url"])
    assert content.headers["content-type"] == "image/jpeg" and content.headers["cache-control"] == "no-store"
    with Image.open(io.BytesIO(content.content)) as photo:
        assert photo.format == "JPEG" and photo.size == (1024, 2048) and not photo.getexif()
    assert b"private-location" not in content.content
    assert len(list((tmp_path / "photos").iterdir())) == 1
    assert not (tmp_path / "unsafe.jpg").exists()
    with zipfile.ZipFile(io.BytesIO(client.get("/api/admin/backup").content)) as archive:
        files = [p for p in archive.namelist() if p.startswith("data/photos/")]
        assert len(files) == 1 and re.fullmatch(r"data/photos/[0-9a-f]{32}\.jpg", files[0])
        assert archive.read(files[0]) == content.content
    assert client.delete(saved["url"]).status_code == 200
    assert client.get(saved["url"]).status_code == 404
    assert not list((tmp_path / "photos").iterdir())
    assert client.get(query).json()["inspections"] == []


def test_db_rollback_leaves_no_orphan_file(tmp_path, monkeypatch):
    client = TestClient(main.app)
    client.post(VISIT, json=DRAFT)

    def simulate_disk_error(*args):
        raise OSError("test failure recording photo activity")

    monkeypatch.setattr(field_store, "audit", simulate_disk_error)
    assert _upload(client, VISIT + "/1", _image()).status_code == 503
    assert client.get(VISIT + "/1").json()["inspection"]["photos"] == []
    assert not list((tmp_path / "photos").iterdir())


def test_bad_photos_do_not_create_files(tmp_path):
    client = TestClient(main.app)
    client.post(VISIT, json=DRAFT)
    path = VISIT + "/1"
    assert _upload(client, path, b"not a JPEG").status_code == 415
    assert _upload(client, path, _image()[:660]).status_code == 415
    assert _upload(client, path, b"x" * (10 * 1024 * 1024 + 1)).status_code == 413
    assert _upload(client, path, b"x" * (11 * 1024 * 1024)).status_code == 413
    assert _upload(client, path, _image(), key="../../invalid").status_code == 422
    assert not (tmp_path / "photos").exists()
    assert client.get(path).json()["inspection"]["photos"] == []
    for fmt in ("PNG", "WEBP"):
        assert _upload(client, path, _image(fmt), key="attachment-" + fmt).status_code == 201


@pytest.mark.real_auth
def test_assigned_agronomist_only_and_draft_visibility(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "PASSWORD_FILE", tmp_path / "password")
    monkeypatch.setattr(auth, "USERS_FILE", tmp_path / "staff.json")
    monkeypatch.setattr(auth, "_SESSIONS", {})
    monkeypatch.setattr(auth, "_FAILED_LOGINS", {})
    monkeypatch.delenv("AGRORADAR_WIFI_DEMO", raising=False)
    monkeypatch.delenv("AGRORADAR_ADMIN_PASSWORD", raising=False)

    def login(payload):
        client = TestClient(main.app)
        principal = client.post("/api/auth/login", json=payload).json()
        client.headers.update({"X-Agro-CSRF": principal["csrf_token"]})
        return client, principal["account_id"]

    admin, _ = login({"password": auth.admin_password()})

    def add(login_name, role):
        account = {"username": login_name, "password": "test-field-account-123"}
        assert admin.post("/api/auth/users", json={**account, "role": role}).status_code == 201
        return login(account)

    agronomist, owner_id = add("field01", "agronomist")
    other, _ = add("field02", "agronomist")
    manager, _ = add("manager01", "manager")
    viewer, _ = add("viewer01", "viewer")
    alert = _alert()
    season = admin.post("/api/fields/1/seasons", json={"year": 2026, "crop": "Соя"}).json()["season"]
    task = admin.post("/api/operations/tasks", json={
        "title": "Проверка у реки", "action": "Осмотреть растения", "field_id": 1,
        "assignee_id": owner_id, "alert_id": alert, "season_id": season["id"]
    }).json()["task"]
    draft = {**DRAFT, "task_id": task["id"]}
    assert other.post(VISIT, json=draft).status_code == 403
    row = agronomist.post(VISIT, json=draft).json()["inspection"]
    assert row["author"] == "field01" and row["author_id"] == owner_id
    assert row["season_id"] == season["id"] and row["alert_id"] == alert
    url = VISIT + "/" + str(row["id"])
    photo = _upload(agronomist, url, _image()).json()["photo"]
    assert TestClient(main.app).get(photo["url"]).status_code == 401
    completed = {**draft, "version": row["version"], "status": "completed"}
    for reader in (manager, viewer, other):
        assert not reader.get(VISIT).json()["inspections"]
        assert reader.get(url).status_code == 403
        assert reader.get(photo["url"]).status_code == 403
        assert reader.put(url, json=completed).status_code == 403
    for reader in (manager, viewer):
        assert reader.post(VISIT, json=draft).status_code == 403
        assert reader.post(WORKS, json={}).status_code == 403
    assert agronomist.put(url, json=completed).status_code == 200
    assert manager.get(url).json()["inspection"]["photos"] == [photo]
    assert other.get(photo["url"]).status_code == 200
    assert _upload(other, url, _image()).status_code == 403
    assert other.delete(photo["url"]).status_code == 403
    assert agronomist.delete(photo["url"]).status_code == 200
    with monitoring.connection() as conn:
        assert conn.execute("SELECT status FROM alerts WHERE id=?", (alert,)).fetchone()[0] == "open"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
