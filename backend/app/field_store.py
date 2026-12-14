"""Transactional field register and crop rotation on the monitoring database."""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import backups, monitoring

router = APIRouter(prefix="/api/fields", tags=["Сезоны и история полей"])
log = logging.getLogger(__name__)


def ensure_fields(conn: sqlite3.Connection) -> None:
    """Initialize an empty/v4 database exactly once, inside the writer lock."""
    if _registered(conn):
        return
    from . import main

    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        # A concurrent worker may have finished while we waited.
        if not _registered(conn):
            backups.before_migration(conn, main.CATALOG_FILE, main.GEOMETRY_FILE)
            legacy = main.legacy_catalog()
            geometries = main.legacy_geometries()
            _migrate(conn, legacy, geometries, not main.CATALOG_FILE.exists())
        if owns_transaction:
            conn.commit()
    except Exception as exc:
        if owns_transaction:
            conn.rollback()
        if isinstance(exc, (ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError,
                            sqlite3.Error, HTTPException, OSError)):
            log.error("Field migration rolled back: %s", type(exc).__name__)
            raise HTTPException(503, "Миграция полей отменена. Проверьте JSON, SQLite и место для резервной копии.") from exc
        raise


def _registered(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='field_schema'").fetchone():
        return False
    version = conn.execute("SELECT version FROM field_schema").fetchone()
    if not version or version[0] != 1:
        raise HTTPException(503, "Версия схемы полей не поддерживается. Проверьте версию приложения.")
    return True


# Each DDL statement is executed individually: executescript would implicitly
# commit a pending transaction and leave an incomplete migration on bad input.
_SCHEMA = (
    """CREATE TABLE field_schema (
        version INTEGER PRIMARY KEY, next_id INTEGER NOT NULL CHECK(next_id>0),
        json_export INTEGER NOT NULL CHECK(json_export IN (0,1))
    )""",
    """CREATE TABLE fields (
        id INTEGER PRIMARY KEY CHECK(id>0),
        name TEXT NOT NULL CHECK(length(trim(name))>0), name_key TEXT NOT NULL,
        crop TEXT NOT NULL, area_ha REAL CHECK(area_ha>=0),
        lat REAL CHECK(lat BETWEEN -90 AND 90), lon REAL CHECK(lon BETWEEN -180 AND 180),
        kind TEXT NOT NULL, description TEXT, sowing_date TEXT, growth_stage TEXT,
        crop_id TEXT, crop_stage_code TEXT, soil_type TEXT, farm TEXT, notes TEXT,
        irrigated INTEGER CHECK(irrigated IN (0,1)), registered_at TEXT,
        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
        extra_json TEXT NOT NULL DEFAULT '{}'
    )""",
    "CREATE UNIQUE INDEX fields_active_name ON fields(name_key) WHERE archived=0",
    """CREATE TABLE field_geometries (
        field_id INTEGER PRIMARY KEY REFERENCES fields(id),
        coordinates TEXT NOT NULL
    )""",
    """CREATE TABLE field_seasons (
        id INTEGER PRIMARY KEY, field_id INTEGER NOT NULL REFERENCES fields(id),
        year INTEGER NOT NULL CHECK(year BETWEEN 1900 AND 2200),
        crop TEXT NOT NULL CHECK(length(trim(crop))>0), variety TEXT,
        sowing_date TEXT, growth_stage TEXT, previous_crop TEXT,
        planned_harvest_date TEXT, harvest_date TEXT,
        planned_yield REAL CHECK(planned_yield>=0),
        actual_yield REAL CHECK(actual_yield>=0), responsible TEXT,
        status TEXT NOT NULL CHECK(status IN ('active','completed')),
        created_at TEXT NOT NULL, completed_at TEXT,
        UNIQUE(field_id,id)
    )""",
    "CREATE INDEX seasons_chronology ON field_seasons(field_id,year DESC,id DESC)",
    "CREATE UNIQUE INDEX seasons_one_active ON field_seasons(field_id) WHERE status='active'",
    """CREATE TABLE field_observations (
        id TEXT NOT NULL, field_id INTEGER NOT NULL REFERENCES fields(id),
        season_id INTEGER, text TEXT NOT NULL, observed_on TEXT,
        recorded_at TEXT, source TEXT, author TEXT,
        extra_json TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY(field_id,id),
        FOREIGN KEY(field_id,season_id) REFERENCES field_seasons(field_id,id)
    )""",
    "CREATE INDEX observations_by_season ON field_observations(season_id,observed_on)",
    "CREATE INDEX observations_by_field ON field_observations(field_id,observed_on)",
)

_FIELD_KEYS = ("id", "name", "crop", "area_ha", "lat", "lon", "kind", "description",
               "sowing_date", "growth_stage", "crop_id", "crop_stage_code", "soil_type",
               "farm", "notes", "irrigated", "registered_at", "archived")
_NOTE_KEYS = ("id", "text", "observed_on", "recorded_at", "source", "author")


def _extra(data, known):
    return json.dumps({k: v for k, v in data.items() if k not in known},
                      allow_nan=False, ensure_ascii=False)


def insert_field(conn, data):
    entry = {key: data.get(key) for key in _FIELD_KEYS}
    entry.update(archived=data.get("archived", False),
                 name_key=data["name"].strip().casefold(),
                 extra_json=_extra(data, _FIELD_KEYS + ("coordinates", "observations", "season_id", "geometry_source")))
    insert(conn, "fields", entry)
    if data.get("coordinates"):
        set_geometry(conn, data["id"], data["coordinates"])


def insert(conn, table, entry):
    # Table/column names come from fixed server models, never arbitrary client keys.
    columns = ",".join(entry)
    values = ",".join("?" for _ in entry)
    return conn.execute(f"INSERT INTO {table}({columns}) VALUES({values})", tuple(entry.values())).lastrowid


def set_geometry(conn, field_id, ring):
    conn.execute("""INSERT INTO field_geometries(field_id,coordinates) VALUES(?,?)
                    ON CONFLICT(field_id) DO UPDATE SET coordinates=excluded.coordinates""",
                 (field_id, json.dumps(ring, allow_nan=False)))


def insert_note(conn, field_id, note, season_id=None):
    entry = {k: note.get(k) for k in _NOTE_KEYS}
    entry.update(field_id=field_id, season_id=season_id, extra_json=_extra(note, _NOTE_KEYS + ("field_id", "season_id")))
    insert(conn, "field_observations", entry)


def _migrate(conn, legacy, geometries, json_export):
    from . import main

    for statement in _SCHEMA:
        conn.execute(statement)
    total_notes = total_rings = 0
    next_id = max(1, legacy["next_id"])
    for current in legacy["fields"]:
        item = dict(current)
        fid = item["id"]
        if type(fid) is not int or fid <= 0 or not isinstance(item["name"], str):
            raise ValueError("Invalid field identity")
        next_id = max(next_id, fid + 1)
        item.setdefault("kind", "user")
        item.setdefault("crop", "")
        ring = item.get("coordinates")
        if ring is None and str(fid) in geometries:
            ring = geometries[str(fid)]["coordinates"]
        if ring is not None:
            checked = main.validate_ring(ring)
            area, lat, lon = main.polygon_area_center(checked)
            item.update(coordinates=checked, area_ha=round(area, 2), lat=round(lat, 6), lon=round(lon, 6))
            total_rings += 1
        elif any(not isinstance(item.get(k), (int, float)) for k in ("lat", "lon", "area_ha")):
            raise ValueError("Field has no location")
        insert_field(conn, item)
        for note in item.get("observations", []):
            insert_note(conn, fid, note)
            total_notes += 1
    for table, count in (("fields", len(legacy["fields"])), ("field_geometries", total_rings),
                         ("field_observations", total_notes)):
        if conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != count:
            raise ValueError(f"Invalid record count: {table}")
    if conn.execute("PRAGMA foreign_key_check").fetchone() or conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("SQLite integrity check failed")
    conn.execute("INSERT INTO field_schema VALUES(1,?,?)", (next_id, json_export))


def rows(conn, field_id=None, *, include_archived=False, geometry=False):
    """Read fields, all their notes and optional rings with two bounded queries."""
    filters, args = [], []
    if field_id is not None:
        filters.append("f.id=?")
        args.append(field_id)
    if not include_archived:
        filters.append("f.archived=0")
    where = (" WHERE " + " AND ".join(filters)) if filters else ""
    ring = "g.coordinates" if geometry else "NULL AS coordinates"
    result = {}
    for row in conn.execute(f"""
        SELECT f.*, s.id AS season_id, g.field_id IS NOT NULL AS traced, {ring}
        FROM fields f LEFT JOIN field_geometries g ON g.field_id=f.id
        LEFT JOIN field_seasons s ON s.field_id=f.id AND s.status='active'
        {where} ORDER BY f.id
    """, args):
        field = dict(row)
        field.pop("name_key")
        field = {**json.loads(field.pop("extra_json")), **field}
        field["archived"] = bool(field["archived"])
        if field["irrigated"] is not None:
            field["irrigated"] = bool(field["irrigated"])
        field["geometry_source"] = "user_drawn" if field.pop("traced") else "demo_generated"
        if coords := field.pop("coordinates"):
            field["coordinates"] = json.loads(coords)
        for key in ("description", "soil_type", "growth_stage", "sowing_date", "crop_id", "crop_stage_code",
                    "farm", "notes"):
            field[key] = field[key] or ""
        field["observations"] = []
        result[field["id"]] = field
    for row in conn.execute(f"""
        SELECT o.* FROM field_observations o JOIN fields f ON o.field_id=f.id
        {where} ORDER BY o.rowid
    """, args):
        note = dict(row)
        fid = note.pop("field_id")
        result[fid]["observations"].append({**json.loads(note.pop("extra_json")), **note})
    return list(result.values())


def active_season(conn, field_id):
    return conn.execute("SELECT * FROM field_seasons WHERE field_id=? AND status='active'", (field_id,)).fetchone()


def require_field(conn, field_id, *, allow_archived=False):
    row = conn.execute("SELECT * FROM fields WHERE id=?", (field_id,)).fetchone()
    if not row or (not allow_archived and row["archived"]):
        raise HTTPException(404, "Поле не найдено или в архиве.")
    return row


def read_fields(field_id=None, *, include_archived=False, geometry=False):
    with monitoring.connection() as conn:
        conn.execute("BEGIN")
        return rows(conn, field_id, include_archived=include_archived, geometry=geometry)


@contextmanager
def write():
    from . import main
    # Acquire the SQLite writer reservation BEFORE reading the old state.
    # This serializes separate worker processes too, not just Python threads.
    with main.CATALOG_LOCK:
        with monitoring.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
        # Older portable tools expect this read-only export on NEW installs.
        # Never replace a migrated user's JSON, even after subsequent edits.
        try:
            with monitoring.connection() as conn:
                conn.execute("BEGIN")
                metadata = conn.execute("SELECT * FROM field_schema").fetchone()
                if metadata["json_export"]:
                    main.save_catalog({"version": 1, "next_id": metadata["next_id"],
                                       "fields": rows(conn, geometry=True)})
        except (OSError, sqlite3.Error) as exc:
            log.warning("SQLite saved; v4 compatibility export failed: %s", type(exc).__name__)


def update(conn, table, pk, values):
    if values:
        assignments = ",".join(f"{key}=?" for key in values)
        conn.execute(f"UPDATE {table} SET {assignments} WHERE id=?", (*values.values(), pk))


def unique_name(conn, name, exclude_id):
    key = name.strip().casefold()
    if conn.execute("SELECT 1 FROM fields WHERE name_key=? AND archived=0 AND id<>?",
                    (key, exclude_id)).fetchone():
        raise HTTPException(409, "Поле с таким названием уже существует")
    return key


def audit(conn, request, action, field_id, details=""):
    conn.execute(
        "INSERT INTO activity(created_at,username,action,field_id,details) VALUES (?,?,?,?,?)",
        (monitoring.timestamp(), request.state.agro_user["username"], action, field_id, details),
    )


def require_season(conn, field_id, season_id):
    row = conn.execute("SELECT * FROM field_seasons WHERE id=? AND field_id=?",
                       (season_id, field_id)).fetchone()
    if not row:
        raise HTTPException(404, "Сезон для выбранного поля не найден.")
    return dict(row)


class Archive(BaseModel):
    archived: bool


@router.put("/{field_id}/archive")
def archive(field_id: int, payload: Archive, request: Request):
    with write() as conn:
        field = require_field(conn, field_id, allow_archived=True)
        if not payload.archived:
            unique_name(conn, field["name"], field_id)
        update(conn, "fields", field_id, {"archived": payload.archived})
        audit(conn, request, "field_archived" if payload.archived else "field_restored", field_id)
    return {"field_id": field_id, "archived": payload.archived}


@router.get("/{field_id}/activity")
def field_activity(field_id: int, request: Request):
    if request.state.agro_user["role"] != "admin":
        raise HTTPException(403, "Журнал доступен администратору.")
    with monitoring.connection() as conn:
        require_field(conn, field_id, allow_archived=True)
        entries = conn.execute("SELECT * FROM activity WHERE field_id=? ORDER BY id DESC LIMIT 200", (field_id,))
        return {"events": [dict(row) for row in entries]}


class SeasonPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    year: int | None = Field(default=None, ge=1900, le=2200)
    crop: str | None = Field(default=None, min_length=1, max_length=80)
    variety: str | None = Field(default=None, max_length=100)
    growth_stage: str | None = Field(default=None, max_length=100)
    previous_crop: str | None = Field(default=None, max_length=80)
    responsible: str | None = Field(default=None, max_length=120)
    sowing_date: str | None = None
    planned_harvest_date: str | None = None
    harvest_date: str | None = None
    planned_yield: float | None = Field(default=None, ge=0)
    actual_yield: float | None = Field(default=None, ge=0)


class SeasonCreate(SeasonPatch):
    year: int = Field(ge=1900, le=2200)
    crop: str = Field(min_length=1, max_length=80)
    status: Literal["active", "completed"] = "active"


def validate_season_dates(data):
    from .main import validate_iso_date

    dates = [validate_iso_date(data.get(key), title) for key, title in (
        ("sowing_date", "Посев"), ("planned_harvest_date", "План уборки"), ("harvest_date", "Уборка"))]
    if dates[0] and any(day and day < dates[0] for day in dates[1:]):
        raise HTTPException(422, "Дата уборки не может быть раньше даты посева.")


def _sync_active(conn, field_id, season):
    """The current profile is consumed by existing agronomy, map and AI routes."""
    if season["status"] != "active":
        return
    field = require_field(conn, field_id)
    values = {k: season[k] or "" for k in ("crop", "sowing_date", "growth_stage")}
    if field["crop"] != season["crop"]:
        values.update(crop_id="", crop_stage_code="")
    elif field["growth_stage"] != season["growth_stage"]:
        # Free-form stage descriptions do not imply any scientific stage code.
        values["crop_stage_code"] = ""
    update(conn, "fields", field_id, values)


@router.get("/{field_id}/seasons")
def seasons(field_id: int):
    with monitoring.connection() as conn:
        require_field(conn, field_id, allow_archived=True)
        result = conn.execute("SELECT * FROM field_seasons WHERE field_id=? ORDER BY year DESC, id DESC",
                              (field_id,))
        return {"seasons": [dict(s) for s in result]}


@router.post("/{field_id}/seasons", status_code=201)
def create_season(field_id: int, payload: SeasonCreate, request: Request):
    values = payload.model_dump()
    validate_season_dates(values)
    with write() as conn:
        require_field(conn, field_id)
        if values["status"] == "active" and active_season(conn, field_id):
            raise HTTPException(409, "Сначала завершите текущий сезон поля.")
        sid = insert(conn, "field_seasons", {**values, "field_id": field_id, "created_at": monitoring.timestamp()})
        season = require_season(conn, field_id, sid)
        _sync_active(conn, field_id, season)
        audit(conn, request, "season_created", field_id, f"Сезон {season['year']} · №{sid}")
    return {"season": season}


@router.put("/{field_id}/seasons/{season_id}")
def edit_season(field_id: int, season_id: int, payload: SeasonPatch, request: Request):
    values = payload.model_dump(exclude_unset=True)
    with write() as conn:
        require_field(conn, field_id)
        previous = require_season(conn, field_id, season_id)
        if request.state.agro_user["role"] != "admin":
            if (request.state.agro_user["role"] != "agronomist" or set(values) != {"growth_stage"}
                    or previous["status"] != "active"):
                raise HTTPException(403, "Можно уточнить только фазу развития текущего сезона.")
        if not values or any(key in values and not values[key] for key in ("year", "crop")):
            raise HTTPException(422, "Укажите корректные изменения сезона.")
        validate_season_dates({**previous, **values})
        update(conn, "field_seasons", season_id, values)
        season = require_season(conn, field_id, season_id)
        _sync_active(conn, field_id, season)
        audit(conn, request, "season_updated", field_id, f"Сезон {season['year']} · №{season_id}")
    return {"season": season}


@router.post("/{field_id}/seasons/{season_id}/complete")
def complete_season(field_id: int, season_id: int, request: Request):
    with write() as conn:
        require_field(conn, field_id)
        season = require_season(conn, field_id, season_id)
        if season["status"] != "active":
            raise HTTPException(409, "Сезон уже завершён.")
        update(conn, "field_seasons", season_id,
               {"status": "completed", "completed_at": monitoring.timestamp()})
        season = require_season(conn, field_id, season_id)
        audit(conn, request, "season_completed", field_id, f"Сезон {season['year']} · №{season_id}")
    return {"season": season}
