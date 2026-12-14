"""Authenticated field observations, retryable mobile submissions and work logs."""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import inspection_photos as images
from . import field_store, monitoring
from .backups import PHOTO_LOCK
from .operations_tasks import ensure_tasks

router = APIRouter(prefix="/api", tags=["Обследования и работы"])
Id = Annotated[int, Field(gt=0, le=2**63 - 1)]
Area = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Finding = Annotated[str, Field(max_length=300)]
InspectionKind = Literal["planned", "frost", "rain", "drought", "wind", "disease",
                         "pests", "growth", "preharvest", "other"]
WorkKind = Literal["tillage", "sowing", "fertilizing", "irrigation", "treatment",
                   "inspection", "harvest", "other"]


class FieldRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    field_id: Id
    season_id: Id | None = None
    comment: str = Field("", max_length=3000)


class Inspection(FieldRecord):
    client_id: str = Field(pattern=images.CLIENT_ID)
    task_id: Id | None = None
    alert_id: Id | None = None
    observed_at: str = Field(max_length=40, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
    kind: InspectionKind
    status: Literal["draft", "completed"] = "draft"
    # Blank means not assessed, never a negative finding.
    plant_state: Finding = ""
    growth_stage: Finding = ""
    disease: Finding = ""
    pests: Finding = ""
    weeds: Finding = ""
    soil: Finding = ""
    drought: Finding = ""
    waterlogging: Finding = ""
    temperature_damage: Finding = ""
    affected_ha: Area | None = None
    follow_up: bool = False

    @field_validator("observed_at")
    @classmethod
    def check_time(cls, value: str) -> str:
        # Keep the recorded local day even if a UTC offset was supplied.
        datetime.fromisoformat(value)
        return value

    def digest(self) -> str:
        payload = self.model_dump_json(exclude={"version"})
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class DraftUpdate(Inspection):
    version: Id


class Work(FieldRecord):
    kind: WorkKind
    worked_on: date
    responsible: str = Field("", max_length=120)
    area_ha: Area | None = None
    result: str = Field("", max_length=2000)
    resources: str = Field("", max_length=1000)


def ensure_inspections(conn: sqlite3.Connection) -> None:
    # execute() keeps the caller's transaction intact, including demo imports.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS field_inspections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            field_id INTEGER NOT NULL REFERENCES fields(id),
            season_id INTEGER,
            task_id INTEGER REFERENCES field_tasks(id),
            alert_id INTEGER REFERENCES alerts(id),
            author TEXT NOT NULL, author_id TEXT NOT NULL,
            observed_at TEXT NOT NULL, kind TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('draft','completed')),
            plant_state TEXT NOT NULL DEFAULT '', growth_stage TEXT NOT NULL DEFAULT '',
            disease TEXT NOT NULL DEFAULT '', pests TEXT NOT NULL DEFAULT '',
            weeds TEXT NOT NULL DEFAULT '', soil TEXT NOT NULL DEFAULT '',
            drought TEXT NOT NULL DEFAULT '', waterlogging TEXT NOT NULL DEFAULT '',
            temperature_damage TEXT NOT NULL DEFAULT '',
            affected_ha REAL CHECK(affected_ha>=0),
            comment TEXT NOT NULL DEFAULT '',
            follow_up INTEGER NOT NULL DEFAULT 0 CHECK(follow_up IN (0,1)),
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            client_id TEXT NOT NULL, initial_hash TEXT NOT NULL, last_hash TEXT NOT NULL,
            UNIQUE(author_id, client_id), UNIQUE(id, field_id),
            FOREIGN KEY(field_id,season_id) REFERENCES field_seasons(field_id,id)
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS inspection_photos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inspection_id INTEGER NOT NULL, field_id INTEGER NOT NULL,
            author TEXT NOT NULL, author_id TEXT NOT NULL, created_at TEXT NOT NULL,
            filename TEXT NOT NULL UNIQUE, description TEXT NOT NULL DEFAULT '',
            client_id TEXT NOT NULL, request_hash TEXT NOT NULL,
            UNIQUE(inspection_id, author_id, client_id),
            FOREIGN KEY(inspection_id, field_id) REFERENCES field_inspections(id, field_id)
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agricultural_operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            field_id INTEGER NOT NULL REFERENCES fields(id),
            season_id INTEGER,
            kind TEXT NOT NULL, worked_on TEXT NOT NULL, responsible TEXT NOT NULL,
            area_ha REAL CHECK(area_ha>=0), comment TEXT NOT NULL DEFAULT '',
            result TEXT NOT NULL DEFAULT '', resources TEXT NOT NULL DEFAULT '',
            author TEXT NOT NULL, author_id TEXT NOT NULL, created_at TEXT NOT NULL,
            FOREIGN KEY(field_id,season_id) REFERENCES field_seasons(field_id,id)
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inspections_field ON field_inspections(field_id, observed_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inspections_task ON field_inspections(task_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inspections_alert ON field_inspections(alert_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_works_field ON agricultural_operations(field_id, worked_on DESC)")


@contextmanager
def _db(write=False):
    with monitoring.connection() as conn:
        ensure_tasks(conn)
        ensure_inspections(conn)
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn


def _account(user):
    # A recreated username must not regain access to the former owner's drafts.
    return user["account_id"] if user["role"] != "admin" else "admin"


def _writer(request):
    user = request.state.agro_user
    if user["role"] not in ("admin", "agronomist"):
        raise HTTPException(403, "Для изменения записи нужны права агронома.")
    return user


def _validate_links(conn, record, user):
    field = conn.execute("SELECT archived,area_ha FROM fields WHERE id=?", (record.field_id,)).fetchone()
    if not field:
        raise HTTPException(404, "Поле не найдено.")
    if field["archived"]:
        raise HTTPException(409, "Поле перенесено в архив.")
    area = record.affected_ha if isinstance(record, Inspection) else record.area_ha
    if area is not None and field["area_ha"] is not None and area > field["area_ha"]:
        raise HTTPException(422, "Площадь участка превышает площадь поля.")
    if record.season_id is not None and not conn.execute(
        "SELECT 1 FROM field_seasons WHERE id=? AND field_id=?", (record.season_id, record.field_id)
    ).fetchone():
        raise HTTPException(422, "Сезон не относится к выбранному полю.")
    if not isinstance(record, Inspection):
        return
    if record.task_id is not None:
        task = conn.execute("SELECT * FROM field_tasks WHERE id=? AND field_id=?",
                            (record.task_id, record.field_id)).fetchone()
        if not task:
            raise HTTPException(422, "Задание не относится к выбранному полю.")
        if user["role"] != "admin" and task["assignee_id"] != _account(user):
            raise HTTPException(403, "Это задание не назначено вам.")
        if task["status"] == "cancelled":
            raise HTTPException(409, "Задание отменено. Проверьте привязку обследования.")
        for key in ("season_id", "alert_id"):
            if task[key] is not None:
                if getattr(record, key) not in (None, task[key]):
                    raise HTTPException(409, "Сезон или предупреждение не соответствует заданию.")
                setattr(record, key, task[key])
    if record.alert_id is not None and not conn.execute(
        "SELECT 1 FROM alerts WHERE id=? AND field_id=?", (record.alert_id, record.field_id)
    ).fetchone():
        raise HTTPException(422, "Предупреждение не относится к выбранному полю.")


def _lookup(conn, inspection_id, user, *, owner_only=False):
    row = conn.execute("SELECT * FROM field_inspections WHERE id=?", (inspection_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Обследование не найдено.")
    if user["role"] != "admin" and row["author_id"] != _account(user):
        if owner_only or row["status"] == "draft":
            raise HTTPException(403, "Это обследование другого сотрудника.")
    return row


def _photo(row):
    data = dict(row)
    data.pop("request_hash")
    data.pop("filename")
    data["url"] = f"/api/inspections/{row['inspection_id']}/photos/{row['id']}"
    return data


def _with_photos(conn, rows):
    items = {}
    for row in rows:
        item = dict(row)
        item.pop("initial_hash")
        item.pop("last_hash")
        item["follow_up"] = bool(row["follow_up"])
        item["photos"] = []
        items[row["id"]] = item
    if items:
        placeholders = ",".join("?" for _ in items)
        for row in conn.execute(
            f"SELECT * FROM inspection_photos WHERE inspection_id IN ({placeholders}) ORDER BY id", tuple(items)
        ):
            items[row["inspection_id"]]["photos"].append(_photo(row))
    return list(items.values())


def _one(conn, inspection_id, user):
    return {"inspection": _with_photos(conn, [_lookup(conn, inspection_id, user)])[0]}


@router.post("/inspections", status_code=201)
def create_inspection(payload: Inspection, request: Request):
    user = _writer(request)
    digest = payload.digest()
    with _db(write=True) as conn:
        # A lost response must also be retryable after the season or task changes.
        existing = conn.execute(
            "SELECT id, initial_hash FROM field_inspections WHERE author_id=? AND client_id=?",
            (_account(user), payload.client_id)
        ).fetchone()
        if existing:
            if digest != existing["initial_hash"]:
                raise HTTPException(409, "Этот черновик уже отправлен с другими данными. Сверьте версии.")
            return _one(conn, existing["id"], user)
        _validate_links(conn, payload, user)
        now = monitoring.timestamp()
        new_id = field_store.insert(conn, "field_inspections", {
            **payload.model_dump(), "author": user["username"], "author_id": _account(user),
            "initial_hash": digest, "last_hash": digest, "created_at": now, "updated_at": now,
        })
        field_store.audit(conn, request, "inspection_" + payload.status, payload.field_id, f"inspection_id={new_id}")
        return _one(conn, new_id, user)


@router.put("/inspections/{inspection_id}")
def edit_inspection(inspection_id: Id, payload: DraftUpdate, request: Request):
    user = _writer(request)
    digest = payload.digest()
    with _db(write=True) as conn:
        row = _lookup(conn, inspection_id, user, owner_only=True)
        if payload.field_id != row["field_id"] or payload.client_id != row["client_id"]:
            raise HTTPException(409, "Нельзя менять поле или идентификатор черновика.")
        if row["last_hash"] == digest:
            return _one(conn, inspection_id, user)
        if row["status"] != "draft" or row["version"] != payload.version:
            raise HTTPException(409, "Обследование уже изменено или завершено. Сверьте версии.")
        _validate_links(conn, payload, user)
        values = payload.model_dump(exclude={"version", "field_id", "client_id"})
        assignments = ",".join(f"{key}=?" for key in values)
        conn.execute(f"""UPDATE field_inspections SET {assignments},
                      last_hash=?, updated_at=?, version=version+1 WHERE id=?""",
                     (*values.values(), digest, monitoring.timestamp(), inspection_id))
        field_store.audit(conn, request, "inspection_" + payload.status, payload.field_id,
                          f"inspection_id={inspection_id}")
        return _one(conn, inspection_id, user)


@router.get("/inspections/{inspection_id}")
def inspection_detail(inspection_id: Id, request: Request):
    with _db() as conn:
        return _one(conn, inspection_id, request.state.agro_user)


def _records(conn, user, field_id, season_id, kind, date_from, date_to, limit, offset, *, works=False, with_photos=False):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "Конечная дата не может быть раньше начальной.")
    if not (1 <= limit <= 1000 and 0 <= offset < 2**63):
        raise HTTPException(422, "Лимит от 1 до 1000, смещение неотрицательное.")
    table, day = ("agricultural_operations", "worked_on") if works else ("field_inspections", "observed_at")
    where = ["1=1"]
    params = []
    if with_photos:
        where.append("EXISTS (SELECT 1 FROM inspection_photos p WHERE p.inspection_id=field_inspections.id)")
    if not works and user["role"] != "admin":
        where.append("(status='completed' OR author_id=?)")
        params.append(_account(user))
    for key, value in (("field_id", field_id), ("season_id", season_id), ("kind", kind)):
        if value is not None:
            where.append(key + "=?")
            params.append(value)
    if date_from:
        where.append(f"{day}>=?")
        params.append(date_from.isoformat())
    if date_to:
        where.append(f"substr({day},1,10)<=?")
        params.append(date_to.isoformat())
    filters = " AND ".join(where)
    return conn.execute(
        f"SELECT * FROM {table} WHERE {filters} ORDER BY {day} DESC, id DESC LIMIT ? OFFSET ?",
        (*params, limit + 1, offset)
    ).fetchall()


@router.get("/inspections")
def list_inspections(request: Request, field_id: Id | None = None, season_id: Id | None = None,
                     kind: InspectionKind | None = None, date_from: date | None = None,
                     date_to: date | None = None, limit: int = 200, offset: int = 0,
                     with_photos: bool = False):
    with _db() as conn:
        rows = _records(conn, request.state.agro_user, field_id, season_id, kind,
                        date_from, date_to, limit, offset, with_photos=with_photos)
        return {"inspections": _with_photos(conn, rows[:limit]), "has_more": len(rows) > limit}


@router.get("/works")
def list_works(request: Request, field_id: Id | None = None, season_id: Id | None = None,
               kind: WorkKind | None = None, date_from: date | None = None,
               date_to: date | None = None, limit: int = 200, offset: int = 0):
    with _db() as conn:
        rows = _records(conn, request.state.agro_user, field_id, season_id, kind,
                        date_from, date_to, limit, offset, works=True)
        return {"works": [dict(row) for row in rows[:limit]], "has_more": len(rows) > limit}


@router.post("/works", status_code=201)
def record_work(payload: Work, request: Request):
    user = _writer(request)
    with _db(write=True) as conn:
        _validate_links(conn, payload, user)
        values = {**payload.model_dump(mode="json"), "responsible": payload.responsible or user["username"],
                  "author": user["username"], "author_id": _account(user), "created_at": monitoring.timestamp()}
        work_id = field_store.insert(conn, "agricultural_operations", values)
        field_store.audit(conn, request, "work_created", payload.field_id, f"work_id={work_id}")
        return {"work": {"id": work_id, **values}}


def _save_photo(inspection_id, request, upload):
    user = request.state.agro_user
    # Decode outside any DB transaction. Revalidate under the write lock to
    # keep cross-tab retries safe and never duplicate a photograph.
    with _db() as conn:
        _lookup(conn, inspection_id, user, owner_only=True)
    encoded = images.render_jpeg(upload.content)
    digest = upload.digest
    path = None
    with PHOTO_LOCK:
        try:
            with _db(write=True) as conn:
                item = _lookup(conn, inspection_id, user, owner_only=True)
                previous = conn.execute(
                    "SELECT * FROM inspection_photos WHERE inspection_id=? AND author_id=? AND client_id=?",
                    (inspection_id, _account(user), upload.client_id)
                ).fetchone()
                if previous:
                    if previous["request_hash"] != digest:
                        raise HTTPException(409, "Фотография с этим кодом уже сохранена с другими данными.")
                    return {"photo": _photo(previous)}
                count = conn.execute("SELECT COUNT(*) FROM inspection_photos WHERE inspection_id=?",
                                     (inspection_id,)).fetchone()[0]
                if count >= images.MAX_PHOTOS:
                    raise HTTPException(409, f"К обследованию можно добавить до {images.MAX_PHOTOS} фотографий.")
                path = images.write_jpeg(encoded)
                values = {
                    "inspection_id": inspection_id, "field_id": item["field_id"], "author": user["username"],
                    "author_id": _account(user), "created_at": monitoring.timestamp(), "filename": path.name,
                    "description": upload.description, "client_id": upload.client_id, "request_hash": digest
                }
                photo_id = field_store.insert(conn, "inspection_photos", values)
                field_store.audit(conn, request, "photo_added", item["field_id"],
                                  f"inspection_id={inspection_id}, photo_id={photo_id}")
                return {"photo": _photo({"id": photo_id, **values})}
        except Exception:
            if path:
                path.unlink(missing_ok=True)
            raise


@router.post("/inspections/{inspection_id}/photos", status_code=201)
async def upload_photo(inspection_id: Id, request: Request):
    _writer(request)
    try:
        upload = await images.read_upload(request)
        return await run_in_threadpool(_save_photo, inspection_id, request, upload)
    except OSError as exc:
        raise HTTPException(503, "Фотография не сохранена. Проверьте свободное место на сервере.") from exc


def _find_photo(conn, inspection_id, photo_id, user, *, deleting=False):
    _lookup(conn, inspection_id, user, owner_only=deleting)
    row = conn.execute("SELECT * FROM inspection_photos WHERE inspection_id=? AND id=?",
                       (inspection_id, photo_id)).fetchone()
    if not row:
        raise HTTPException(404, "Фотография не найдена.")
    if deleting and user["role"] != "admin" and row["author_id"] != _account(user):
        raise HTTPException(403, "Можно удалять только свои фотографии.")
    return row


@router.get("/inspections/{inspection_id}/photos/{photo_id}", response_class=Response)
def read_photo(inspection_id: Id, photo_id: Id, request: Request):
    with PHOTO_LOCK, _db() as conn:
        row = _find_photo(conn, inspection_id, photo_id, request.state.agro_user)
        try:
            content = images.photo_path(row["filename"]).read_bytes()
        except OSError as exc:
            raise HTTPException(404, "Файл фотографии недоступен.") from exc
    return Response(content, media_type="image/jpeg")


@router.delete("/inspections/{inspection_id}/photos/{photo_id}")
def delete_photo(inspection_id: Id, photo_id: Id, request: Request):
    user = _writer(request)
    with PHOTO_LOCK:
        with _db(write=True) as conn:
            row = _find_photo(conn, inspection_id, photo_id, user, deleting=True)
            path = images.photo_path(row["filename"])
            conn.execute("DELETE FROM inspection_photos WHERE id=?", (photo_id,))
            field_store.audit(conn, request, "photo_deleted", row["field_id"],
                              f"inspection_id={inspection_id}, photo_id={photo_id}")
        # A failed DB commit must never leave a live reference to a missing file.
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(503, "Запись удалена, но файл на сервере удалить не удалось.") from exc
    return {"deleted": True}
