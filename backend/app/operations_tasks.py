"""Assignment and status history in the existing field_tasks register.

Account ids authorize work. A legacy assigned_to name is display-only, including
when a later employee happens to use the same login. Task mutations never edit alerts.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from .auth import agronomist_name
from .monitoring import connection, timestamp

router = APIRouter(prefix="/api/operations/tasks", tags=["Действия агронома"])


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    field_id: int = Field(gt=0)
    title: str = Field(min_length=4, max_length=160)
    action: str = Field(min_length=5, max_length=1200)
    assigned_to: str = Field(default="", max_length=80)  # v4 clients only
    assignee_id: str | None = Field(default=None, min_length=1, max_length=80)
    due_date: str | None = None
    alert_id: int | None = Field(default=None, gt=0)
    season_id: int | None = Field(default=None, gt=0)
    work_type: str = Field(default="Обследование", min_length=1, max_length=80)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    comments: str = Field(default="", max_length=1200)


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["planned", "accepted", "in_progress", "done", "cancelled"]
    completion_note: str = Field(default="", max_length=1000)


class TaskAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignee_id: str = Field(min_length=1, max_length=80)


def ensure_tasks(conn: sqlite3.Connection) -> None:
    """Upgrade v4 once, including when called inside another module's transaction."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_history'").fetchone():
        return
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS field_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                field_id INTEGER NOT NULL REFERENCES fields(id),
                field_name TEXT NOT NULL,
                title TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'planned'
                    CHECK(status IN ('planned','accepted','in_progress','done','cancelled')),
                assigned_to TEXT NOT NULL DEFAULT '',
                due_date TEXT,
                alert_id INTEGER REFERENCES alerts(id),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                created_by TEXT NOT NULL,
                completed_at TEXT,
                completion_note TEXT NOT NULL DEFAULT ''
            )""")
        present = {row[1] for row in conn.execute("PRAGMA table_info(field_tasks)")}
        for name, kind in (
            ("assignee_id", "TEXT"),
            ("season_id", "INTEGER REFERENCES field_seasons(id)"),
            ("work_type", "TEXT"),
            ("priority", "TEXT CHECK(priority IN ('low','normal','high','urgent'))"),
            ("comments", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in present:
                conn.execute(f"ALTER TABLE field_tasks ADD COLUMN {name} {kind}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_field_status ON field_tasks(field_id,status,id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_mine ON field_tasks(assignee_id,status,due_date)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_season ON field_tasks(season_id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL REFERENCES field_tasks(id),
                status TEXT NOT NULL,
                assignee_id TEXT,
                assigned_to TEXT NOT NULL,
                actor TEXT,
                actor_id TEXT,
                created_at TEXT NOT NULL,
                completion_note TEXT NOT NULL,
                event TEXT NOT NULL
            )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_task_history ON task_history(task_id,id)")
        # Only the last known state exists in v4. Do not invent actors or prior transitions.
        conn.execute("""
            INSERT INTO task_history(task_id,status,assignee_id,assigned_to,created_at,completion_note,event)
            SELECT id,status,assignee_id,assigned_to,updated_at,completion_note,'legacy'
            FROM field_tasks WHERE NOT EXISTS (
                SELECT 1 FROM task_history WHERE task_id=field_tasks.id
            )""")
        if owns_transaction:
            conn.commit()
    except Exception:
        if owns_transaction:
            conn.rollback()
        raise


def _iso_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("Date must be in canonical YYYY-MM-DD format")
        return parsed.isoformat()
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Дата выполнения должна быть ГГГГ-ММ-ДД.") from exc


def _task(conn, task_id: int) -> sqlite3.Row:
    row = conn.execute("""
        SELECT t.*,coalesce(f.archived,1) AS field_archived
        FROM field_tasks t LEFT JOIN fields f ON t.field_id=f.id WHERE t.id=?""", (task_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Задание не найдено.")
    return row


def _serialize(row: sqlite3.Row, today: str) -> dict:
    due = row["due_date"] if row["status"] not in ("done", "cancelled") else None
    return {**dict(row), "overdue": bool(due and due < today), "due_today": due == today,
            "field_archived": bool(row["field_archived"])}


def _record(conn, task_id: int, user: dict, event: str) -> dict:
    """Status, assignment, result and audit row are committed atomically."""
    row = _task(conn, task_id)
    conn.execute("""
        INSERT INTO task_history(task_id,status,assignee_id,assigned_to,actor,actor_id,
                                 created_at,completion_note,event)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (task_id, row["status"], row["assignee_id"], row["assigned_to"], user["username"],
         user.get("account_id"), row["updated_at"], row["completion_note"], event))
    conn.execute("INSERT INTO activity(created_at,username,action,field_id,details) VALUES(?,?,?,?,?)",
                 (row["updated_at"], user["username"], "task_" + event, row["field_id"], f"task_id={task_id}"))
    return _serialize(row, date.today().isoformat())


@router.get("")
def list_tasks(request: Request, field_id: int | None = None, limit: int = 200,
               mine: bool = False, offset: int = 0):
    if not 1 <= limit <= 500 or offset < 0:
        raise HTTPException(422, "Лимит 1–500, смещение не может быть отрицательным.")
    filters, params = [], []
    if field_id is not None:
        if field_id <= 0:
            raise HTTPException(422, "Некорректный идентификатор поля.")
        filters.append("t.field_id=?")
        params.append(field_id)
    if mine:
        filters.append("t.assignee_id=?")
        params.append(request.state.agro_user.get("account_id"))
    where = (" WHERE " + " AND ".join(filters)) if filters else ""
    today = date.today().isoformat()
    with connection() as conn:
        ensure_tasks(conn)
        rows = conn.execute(f"""
            SELECT t.*,coalesce(f.archived,1) AS field_archived
            FROM field_tasks t LEFT JOIN fields f ON t.field_id=f.id{where}
            ORDER BY t.status IN ('done','cancelled'), t.due_date IS NULL, t.due_date,
                     CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                     t.id DESC LIMIT ? OFFSET ?""", (*params, limit + 1, offset)).fetchall()
    return {"tasks": [_serialize(row, today) for row in rows[:limit]], "has_more": len(rows) > limit}


@router.get("/{task_id}/history")
def task_history(task_id: int):
    with connection() as conn:
        ensure_tasks(conn)
        _task(conn, task_id)
        return {"history": [dict(row) for row in conn.execute(
            "SELECT * FROM task_history WHERE task_id=? ORDER BY id", (task_id,))]}


@router.put("/{task_id}/assignee")
def assign_task(task_id: int, payload: TaskAssignment, request: Request):
    username = agronomist_name(payload.assignee_id)
    with connection() as conn:
        ensure_tasks(conn)
        conn.execute("BEGIN IMMEDIATE")
        old = _task(conn, task_id)
        if old["field_archived"]:
            raise HTTPException(409, "Нельзя переназначить задание архивного или недоступного поля.")
        if old["status"] in ("done", "cancelled"):
            raise HTTPException(409, "Нельзя назначить закрытое задание.")
        if old["assignee_id"] == payload.assignee_id:
            raise HTTPException(409, "Этот сотрудник уже назначен.")
        conn.execute("""
            UPDATE field_tasks SET assigned_to=?,assignee_id=?,status='planned',updated_at=?
            WHERE id=?""", (username, payload.assignee_id, timestamp(), task_id))
        return {"saved": True, "task": _record(conn, task_id, request.state.agro_user, "assigned")}


def build_tasks_router(find_field: Callable[[int], dict]) -> APIRouter:
    @router.post("", status_code=status.HTTP_201_CREATED)
    def create_task(payload: TaskCreate, request: Request):
        field = find_field(payload.field_id)
        due = _iso_date(payload.due_date)
        assignee = agronomist_name(payload.assignee_id) if payload.assignee_id else payload.assigned_to
        user = request.state.agro_user
        with connection() as conn:
            ensure_tasks(conn)
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM fields WHERE id=? AND archived=0", (field["id"],)).fetchone():
                raise HTTPException(409, "Нельзя назначить задание архивному полю.")
            if payload.alert_id is not None and not conn.execute(
                "SELECT 1 FROM alerts WHERE id=? AND field_id=?", (payload.alert_id, field["id"])
            ).fetchone():
                raise HTTPException(422, "Предупреждение не относится к выбранному полю.")
            season_id = payload.season_id
            if season_id is not None:
                if not conn.execute("SELECT 1 FROM field_seasons WHERE id=? AND field_id=?",
                                    (season_id, field["id"])).fetchone():
                    raise HTTPException(422, "Сезон не относится к выбранному полю.")
            elif "season_id" not in payload.model_fields_set:
                active = conn.execute("SELECT id FROM field_seasons WHERE field_id=? AND status='active'",
                                      (field["id"],)).fetchone()
                season_id = active["id"] if active else None
            now = timestamp()
            cursor = conn.execute("""
                INSERT INTO field_tasks
                 (field_id,field_name,title,action,status,assigned_to,due_date,alert_id,created_at,
                  updated_at,created_by,assignee_id,season_id,work_type,priority,comments)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (field["id"], field["name"], payload.title, payload.action, "planned", assignee,
                 due, payload.alert_id, now, now, user["username"], payload.assignee_id,
                 season_id, payload.work_type, payload.priority, payload.comments))
            return {"created": True, "task": _record(conn, cursor.lastrowid, user, "created")}

    @router.put("/{task_id}")
    def update_task(task_id: int, payload: TaskUpdate, request: Request):
        user = request.state.agro_user
        note = payload.completion_note.strip()
        with connection() as conn:
            ensure_tasks(conn)
            conn.execute("BEGIN IMMEDIATE")
            old = _task(conn, task_id)
            if user["role"] != "admin":
                if (user["role"] != "agronomist" or not old["assignee_id"]
                        or old["assignee_id"] != user.get("account_id")):
                    raise HTTPException(403, "Задание не назначено вашей учётной записи.")
                if payload.status in ("planned", "cancelled"):
                    raise HTTPException(403, "Отмена и переназначение доступны администратору.")
            if payload.status == "done" and not note:
                raise HTTPException(422, "Укажи результат выполненной проверки.")
            allowed = {
                "planned": {"accepted", "in_progress", "cancelled"},
                "accepted": {"in_progress", "done", "cancelled"},
                "in_progress": {"done", "cancelled"},
                "done": set(),
                "cancelled": set(),
            }
            if user["role"] == "admin":
                # Preserve v4 clients' direct closure and reopening with the old result in history.
                allowed["planned"].add("done")
                allowed["done"].add("in_progress")
                allowed["cancelled"].add("planned")
                allowed["in_progress"].add("planned")
                allowed["accepted"].add("planned")
            if payload.status not in allowed[old["status"]]:
                raise HTTPException(409, "Переход недоступен. Обнови список и проверь состояние задания.")
            now = timestamp()
            done = payload.status == "done"
            conn.execute("""
                UPDATE field_tasks SET status=?,updated_at=?,completion_note=?,completed_at=? WHERE id=?""",
                (payload.status, now, note if done else "", now if done else None, task_id))
            return {"saved": True, "task": _record(conn, task_id, user, payload.status)}

    return router
