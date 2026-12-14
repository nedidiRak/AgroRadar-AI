"""OpenWeather request accounting and immutable, dated forecast samples.

A network attempt costs one unit, even on a timeout or retry. A cached forecast
does not cost a new unit and is never re-stamped with the time it was viewed.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException


def _setting(name: str, default: int, low: int, high: int) -> int:
    try:
        return min(high, max(low, int(os.getenv("AGRORADAR_WEATHER_" + name, str(default)))))
    except ValueError:
        return default


def stale_minutes() -> int:
    return _setting("STALE_MINUTES", 180, 1, 1440)


def retention_days() -> int:
    return _setting("RETENTION_DAYS", 180, 1, 3650)


def budget(*, reserve: bool = False) -> dict:
    """Atomically account for all workers sharing the same local DB, UTC days."""
    from .monitoring import connection
    try:
        with connection() as conn:
            if reserve:
                conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            midnight = (int(now) // 86400) * 86400
            minute = now - 60
            counts = conn.execute(
                """SELECT count(*) FILTER (WHERE sent_at>=?),
                          count(*) FILTER (WHERE sent_at>?)
                   FROM weather_requests WHERE sent_at>=?""",
                (midnight, minute, min(midnight, minute)),
            ).fetchone()
            daily = _setting("DAILY_LIMIT", 900, 0, 1000000)
            per_minute = _setting("MINUTE_LIMIT", 50, 0, 10000)
            if reserve:
                if counts[0] >= daily or counts[1] >= per_minute:
                    raise HTTPException(503, "Достигнут заданный лимит запросов OpenWeather. "
                                             "Проверьте бюджет в настройках мониторинга.")
                conn.execute("DELETE FROM weather_requests WHERE sent_at<?", (min(midnight, minute),))
                conn.execute("INSERT INTO weather_requests(sent_at) VALUES (?)", (now,))
            return {"daily_limit": daily, "daily_used": counts[0] + int(reserve),
                    "minute_limit": per_minute, "minute_used": counts[1] + int(reserve)}
    except (sqlite3.Error, OSError) as exc:
        # Never dispatch a request if the accounting database cannot be reached.
        raise HTTPException(503, "Не удалось проверить локальный бюджет OpenWeather.") from exc


def reserve_request() -> None:
    budget(reserve=True)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _utc(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def archive_sample(conn: sqlite3.Connection, field: dict) -> bool:
    """Return False on duplicate delivery; keep the original timestamp and rules."""
    received = field["forecast_updated_at"]
    forecast = field["forecast"]
    points = [point for day in field["five_day_forecast"]["days"] for point in day["points"]]
    if not points or forecast["source"] != "openweather_forecast_3h":
        return False
    analysis = field["risk_analysis"]
    crop = field["crop_risk_analysis"]
    rules = f'AgroRisk {analysis["version"]} / {crop["version"]} / {crop["ruleset_version"]}'
    predicted = {**forecast, "period_hours": 120, "points": points, "sample_count": len(points)}
    screening = {"weather": analysis, "crop": crop, "field_context": {
        key: field.get(key) for key in ("crop", "crop_id", "crop_stage_code", "growth_stage", "sowing_date")
    }}
    inserted = conn.execute(
        """INSERT INTO weather_snapshots
           (field_id, received_at, period_from, period_to, source, rules_version,
            lat, lon, weather_json, forecast_json, risk_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(field_id,received_at) DO NOTHING""",
        (field["id"], received, _utc(points[0]["timestamp"]), _utc(points[-1]["timestamp"]),
         forecast["source"], rules, field["lat"], field["lon"],
         _json(field["weather"]), _json(predicted), _json(screening)),
    )
    if not inserted.rowcount:
        return False
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days())
    conn.execute("DELETE FROM weather_snapshots WHERE received_at<?", (cutoff.isoformat(),))
    return True


def record_failure(field: dict, detail: str) -> None:
    """Retain the latest sanitized provider error without overwriting a success."""
    from .monitoring import connection
    key = os.getenv("OPENWEATHER_API_KEY", "").strip()
    if key:
        detail = detail.replace(key, "…")
    with connection() as conn:
        conn.execute(
            """INSERT INTO weather_failures (field_id, failed_at, detail, lat, lon)
               VALUES (?,?,?,?,?) ON CONFLICT(field_id) DO UPDATE SET
               failed_at=excluded.failed_at,detail=excluded.detail,lat=excluded.lat,lon=excluded.lon""",
            (field["id"], datetime.now(timezone.utc).isoformat(), detail[:400], field["lat"], field["lon"]),
        )


def latest_samples(field_ids: list[int]) -> dict[int, sqlite3.Row]:
    """One bounded batch query per 400 fields; no N+1 SQLite connections."""
    from .monitoring import connection
    records = {}
    if not field_ids:
        return records
    with connection() as conn:
        for i in range(0, len(field_ids), 400):
            page = field_ids[i:i + 400]
            placeholders = ",".join("?" for _ in page)
            rows = conn.execute(
                f"""SELECT f.id AS field_id,s.received_at,s.lat,s.lon,s.weather_json,s.forecast_json,
                           e.failed_at,e.detail
                    FROM fields AS f LEFT JOIN weather_snapshots AS s
                      ON s.id=(SELECT id FROM weather_snapshots WHERE field_id=f.id
                               ORDER BY received_at DESC LIMIT 1)
                    LEFT JOIN weather_failures AS e
                      ON e.field_id=f.id AND e.lat=f.lat AND e.lon=f.lon
                    WHERE f.id IN ({placeholders})""",
                page,
            )
            records.update((row["field_id"], row) for row in rows)
    return records


def cached_conditions(field: dict, row: sqlite3.Row | None) -> dict:
    """Read the latest forecast for these coordinates, never a moved field."""
    failure = {}
    if row and row["failed_at"] and row["failed_at"] > (row["received_at"] or ""):
        failure = {"weather_error": row["detail"], "weather_failed_at": row["failed_at"]}
    if row is None or not row["received_at"] or (row["lat"], row["lon"]) != (field["lat"], field["lon"]):
        return {"forecast_state": "unavailable", "forecast_updated_at": None,
                "weather_error": "Нет сохранённого прогноза для этих координат. "
                                 "Администратор может обновить поле в разделе погоды.", **failure}
    from .five_day import build_five_day_forecast
    received = datetime.fromisoformat(row["received_at"])
    now = datetime.now(timezone.utc)
    age = now - received
    stored = json.loads(row["forecast_json"])
    points = [p for p in stored["points"] if p["timestamp"] <= received.timestamp() + 86400]
    if (age < timedelta() or age >= timedelta(minutes=stale_minutes())
            or not points or points[-1]["timestamp"] <= now.timestamp()):
        return {"forecast_state": "stale", "forecast_updated_at": row["received_at"],
                "weather_error": "Прогноз устарел. Последние значения доступны в архиве. "
                                 "Обновите данные для оценки риска."}
    # Re-evaluate only for display, using the current crop and phase. The
    # archived research record always retains the original context and rules.
    forecast = {**stored, "period_hours": 24, "sample_count": len(points), "points": points}
    return {"forecast_state": "fresh", "forecast_updated_at": row["received_at"], **failure,
            "weather": json.loads(row["weather_json"]), "forecast": forecast,
            "five_day_forecast": build_five_day_forecast(
                stored["points"], stored["source"], field, issued_at=int(received.timestamp()))}
