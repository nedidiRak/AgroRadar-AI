"""v5 upgrade, season history and offline recovery on separate temporary copies."""
import io
import json
import sqlite3
import zipfile
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import main, monitoring
from app.restore import restore


RING = [[36.0, 50.0], [36.01, 50.0], [36.01, 50.01], [36.0, 50.01], [36.0, 50.0]]


def write_legacy():
    item = {
        "id": 41, "name": "Поле у леса", "crop": "Соя", "kind": "user",
        "soil_type": "Суглинок", "description": "Старый каталог",
        "observations": [{"id": "untimed", "text": "Запись без даты"}],
    }
    legacy = {"version": 1, "next_id": 101, "fields": [item]}
    main.CATALOG_FILE.write_text(json.dumps(legacy), encoding="utf-8")
    main.GEOMETRY_FILE.write_text(json.dumps({"41": {"coordinates": RING}}), encoding="utf-8")
    with closing(sqlite3.connect(monitoring.DATABASE_FILE)) as conn:
        conn.executescript("""
            CREATE TABLE field_tasks(id INTEGER PRIMARY KEY, field_id INTEGER, assigned_to TEXT);
            INSERT INTO field_tasks VALUES(7, 41, 'Старый сотрудник');
            CREATE TABLE activity(id INTEGER PRIMARY KEY, created_at TEXT, username TEXT, action TEXT,
                                  field_id INTEGER, details TEXT);
            INSERT INTO activity VALUES(1, NULL, 'admin', 'legacy', 41, '');
        """)
    return legacy


def test_upgrade_backup_preservation_restart_and_next_id(tmp_path):
    write_legacy()
    client = TestClient(main.app)
    originals = [p.read_bytes() for p in (main.CATALOG_FILE, main.GEOMETRY_FILE)]
    field = client.get("/api/fields/41").json()
    assert field["geometry_source"] == "user_drawn"
    assert field["soil_type"] == "Суглинок"
    assert field["registered_at"] is field["season_id"] is None
    assert field["observations"][0]["observed_on"] is None
    assert client.get("/api/fields/41/seasons").json()["seasons"] == []
    assert client.get("/api/fields.geojson").json()["features"][0]["geometry"]["coordinates"] == [RING]
    assert client.put("/api/fields/41", json={"name": "Новое имя", "crop": "Соя"}).status_code == 200
    assert TestClient(main.app).get("/api/fields/41").json()["name"] == "Новое имя"
    assert client.post("/api/fields", json={
        "name": "Следующее", "crop": "Рапс", "coordinates": RING
    }).json()["field"]["id"] == 101
    with monitoring.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM field_observations").fetchone()[0] == 1
        assert conn.execute("SELECT assigned_to FROM field_tasks WHERE id=7").fetchone()[0] == "Старый сотрудник"
        assert conn.execute("SELECT action FROM activity WHERE id=1").fetchone()[0] == "legacy"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    assert originals == [p.read_bytes() for p in (main.CATALOG_FILE, main.GEOMETRY_FILE)]
    archive, = (tmp_path / "backups").glob("before-v5-*.zip")
    restored = restore(archive, tmp_path / "old")
    with closing(sqlite3.connect(restored / "monitoring.sqlite3")) as conn:
        assert conn.execute("SELECT count(*) FROM field_tasks").fetchone()[0] == 1
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='fields'").fetchone()
    assert (restored / "fields.json").read_bytes() == originals[0]


def test_upgrade_failure_rolls_back_sql_and_retries_after_repair(tmp_path):
    legacy = write_legacy()
    duplicate = {"id": 41, "name": "Неверная запись", "crop": "Соя"}
    legacy["fields"].append(duplicate)
    main.CATALOG_FILE.write_text(json.dumps(legacy), encoding="utf-8")
    client = TestClient(main.app)
    assert client.get("/api/fields").status_code == 503
    with closing(sqlite3.connect(monitoring.DATABASE_FILE)) as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='fields'").fetchone()
        assert conn.execute("SELECT count(*) FROM field_tasks").fetchone()[0] == 1
    assert json.loads(main.CATALOG_FILE.read_text(encoding="utf-8")) == legacy
    assert list((tmp_path / "backups").glob("before-v5-*.zip"))
    legacy["fields"].pop()
    main.CATALOG_FILE.write_text(json.dumps(legacy), encoding="utf-8")
    assert len(client.get("/api/fields").json()) == 1


def test_crop_rotation_edit_archive_and_restore():
    client = TestClient(main.app)
    field = client.post("/api/fields", json={
        "name": "Участок", "crop": "Горох", "farm": "Север", "irrigated": False,
        "notes": "Контроль", "coordinates": RING,
    }).json()["field"]
    assert field["irrigated"] is False and field["registered_at"] and field["farm"] == "Север"
    url = f"/api/fields/{field['id']}"
    old = {"year": 2024, "crop": "Горох", "actual_yield": 0.0, "status": "completed"}
    assert client.post(f"{url}/seasons", json=old).status_code == 201
    live = {"year": 2025, "crop": "Соя", "sowing_date": "2025-03-26", "planned_yield": 3.7}
    season = client.post(f"{url}/seasons", json=live).json()["season"]
    assert client.post(f"{url}/seasons", json=live).status_code == 409
    specific = f"{url}/seasons/{season['id']}"
    assert client.put(specific, json={"harvest_date": "2025-01-10"}).status_code == 422
    assert client.put(specific, json={"actual_yield": -1}).status_code == 422
    assert client.put(specific, json={"actual_yield": 2.8}).status_code == 200
    assert client.get(url).json()["crop"] == "Соя"
    note = client.post(url + "/observations", json={"text": "Проверено"}).json()["observation"]
    assert note["season_id"] == season["id"] and note["author"] == "admin"
    assert client.post("/api/fields/1/observations", json={
        "text": "Другое поле", "season_id": season["id"]
    }).status_code == 404
    assert client.post(specific + "/complete").status_code == 200
    assert client.post(specific + "/complete").status_code == 409
    assert client.post(f"{url}/seasons", json={"year": 2026, "crop": "Овёс"}).status_code == 201
    assert client.put(url + "/archive", json={"archived": True}).status_code == 200
    assert client.get(url).status_code == 404
    assert client.get("/api/fields?include_archived=true").json()[-1]["archived"]
    seasons = client.get(f"{url}/seasons").json()["seasons"]
    assert [(s["year"], s["actual_yield"]) for s in seasons] == [(2026, None), (2025, 2.8), (2024, 0.0)]
    assert client.put(url + "/archive", json={"archived": False}).status_code == 200
    assert client.get(url).json()["observations"][0]["season_id"] == season["id"]
    assert client.get(url + "/activity").json()["events"][0]["action"] == "field_restored"


def test_recover_complete_copy_in_another_data_directory(monkeypatch, tmp_path):
    client = TestClient(main.app)
    sid = client.post("/api/fields/1/seasons", json={"year": 2026, "crop": "Соя"}).json()["season"]["id"]
    data = {"field_id": 1, "season_id": sid}
    assert client.post("/api/works", json={**data, "kind": "sowing", "worked_on": "2026-03-02"}).status_code == 201
    inspection = client.post("/api/inspections", json={
        **data, "kind": "planned", "observed_at": "2026-04-15T11:00",
        "client_id": "restore-test", "status": "completed",
    }).json()["inspection"]
    image = io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(image, "JPEG")
    url = f"/api/inspections/{inspection['id']}/photos"
    photo = client.post(url, data={"client_id": "restore-photo"},
                        files={"file": ("field.jpg", image.getvalue(), "image/jpeg")}).json()["photo"]
    actual = client.get(photo["url"]).content
    (tmp_path / "photos" / "secret.txt").write_text("private", encoding="utf-8")
    (tmp_path / "viewer_accounts.json").write_text("private", encoding="utf-8")
    with closing(sqlite3.connect(tmp_path / "ui_layouts.sqlite3")) as db:
        db.executescript("CREATE TABLE workspaces(account TEXT); INSERT INTO workspaces VALUES('admin');")
    archive = tmp_path / "export.zip"
    archive.write_bytes(client.get("/api/admin/backup").content)
    with zipfile.ZipFile(archive) as z:
        assert all("secret" not in name and "accounts" not in name for name in z.namelist())
    restored = restore(archive, tmp_path / "another")
    with closing(sqlite3.connect(restored / "ui_layouts.sqlite3")) as db:
        assert db.execute("SELECT account FROM workspaces").fetchone()[0] == "admin"
    with pytest.raises(FileExistsError):
        restore(archive, restored)
    marker = monitoring.DATABASE_FILE.read_bytes()
    monkeypatch.setattr(monitoring, "DATABASE_FILE", restored / "monitoring.sqlite3")
    monkeypatch.setattr(main, "CATALOG_FILE", restored / "fields.json")
    monkeypatch.setattr(main, "GEOMETRY_FILE", restored / "field_geometries.json")
    other = TestClient(main.app)
    assert other.get("/api/fields/1").json()["season_id"] == sid
    assert other.get(photo["url"]).content == actual and actual.startswith(b"\xff\xd8")
    with monitoring.connection() as conn:
        assert conn.execute("SELECT count(*) FROM agricultural_operations WHERE season_id=?", (sid,)).fetchone()[0] == 1
    assert marker == (tmp_path / "monitoring.sqlite3").read_bytes()


def test_restore_rejects_unexpected_archive_entries(tmp_path):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("BACKUP_README.json", json.dumps({
            "product": "AgroRadar AI", "included": ["../injected.txt"]}))
        bundle.writestr("data/../injected.txt", "unexpected")
    with pytest.raises(ValueError):
        restore(archive, tmp_path / "new")
    assert not (tmp_path / "new").exists() and not (tmp_path / "injected.txt").exists()


def test_concurrent_seasons_allow_only_one_active():
    from concurrent.futures import ThreadPoolExecutor

    def start(year):
        with TestClient(main.app) as client:
            return client.post("/api/fields/1/seasons", json={"year": year, "crop": "Пшеница"}).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(start, range(2024, 2028))) == [201, 409, 409, 409]
    with monitoring.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM field_seasons WHERE status='active'").fetchone()[0] == 1


def test_backup_refuses_incomplete_photo_storage():
    with monitoring.connection() as conn:
        conn.execute("CREATE TABLE inspection_photos(filename TEXT)")
        conn.execute("INSERT INTO inspection_photos VALUES(?)", ("a" * 32 + ".jpg",))
    reply = TestClient(main.app).get("/api/admin/backup")
    assert reply.status_code == 503
    assert "application/zip" not in reply.headers["content-type"]
