"""Field Management weather integration. All HTTP responses are controlled fakes."""
import asyncio
import sqlite3
import time
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main, monitoring, weather_store


@pytest.fixture
def provider(monkeypatch):
    main._CACHE.clear()
    monkeypatch.setenv("OPENWEATHER_API_KEY", "MOCK_TOKEN_NOT_FOR_EXPORT")
    monkeypatch.setenv("AGRORADAR_AUTO_MONITOR", "0")
    monkeypatch.setenv("AGRORADAR_WATER_CONTEXT", "0")
    for option in ("MINUTE_LIMIT", "DAILY_LIMIT", "STALE_MINUTES", "RETENTION_DAYS"):
        monkeypatch.delenv("AGRORADAR_WEATHER_" + option, raising=False)

    state = {"calls": [], "status": 200}

    async def handler(request):
        endpoint = request.url.path.split("/")[-1]
        state["calls"].append(endpoint)
        await asyncio.sleep(.01)
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"message": "MOCK_TOKEN_NOT_FOR_EXPORT"})
        now = int(time.time())
        if endpoint == "weather":
            return httpx.Response(200, json={"dt": now, "main": {"temp": 6, "humidity": 70}})
        return httpx.Response(200, json={"list": [
            {"dt": now + 3600 + i * 10800,
             "main": {"temp": 2, "temp_min": -1, "humidity": 60},
             "wind": {"speed": 3, "gust": 7}} for i in range(40)]})

    client = httpx.AsyncClient
    monkeypatch.setattr(main.httpx, "AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(handler)))
    yield state
    main._CACHE.clear()


def test_read_paths_spend_nothing_and_two_refreshes_archive_two_runs(provider):
    client = TestClient(main.app)
    for endpoint in ("/api/dashboard", "/api/reports/overview.csv", "/api/reports/field/1",
                     "/api/fields/1/agronomy", "/api/operations/overview"):
        assert client.get(endpoint).status_code == 200
    assert provider["calls"] == []
    field = client.get("/api/dashboard").json()["fields"][0]
    assert field["forecast_state"] == "unavailable"
    assert field["forecast_updated_at"] is None
    for _ in range(2):
        update = client.post("/api/fields/1/refresh")
        assert update.status_code == 200, update.text
    assert len(provider["calls"]) == 4
    main._CACHE.clear()  # simulate a restart; the last forecast survives
    overview = client.get("/api/dashboard").json()
    assert overview["degraded_count"] == 3
    field = overview["fields"][0]
    assert field["forecast_state"] == "fresh" and field["risk"]["level"] == "high"
    assert field["forecast_updated_at"] == update.json()["forecast_updated_at"]
    assert client.get("/api/reports/overview.csv").status_code == 200
    assert len(provider["calls"]) == 4
    archive = client.get("/api/operations/fields/1/weather-snapshots").json()["entries"]
    assert len(archive) == 2
    assert archive[0]["received_at"] > archive[1]["received_at"]
    assert archive[0]["period_from"] < archive[0]["period_to"]
    assert "AgroRisk 3.0" in archive[0]["rules_version"]
    assert len(archive[0]["forecast"]["points"]) == 40
    assert "MOCK_TOKEN_NOT_FOR_EXPORT" not in str(archive)
    with monitoring.connection() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute("UPDATE weather_snapshots SET received_at='2024-01-01'")
        assert conn.execute("SELECT COUNT(*) FROM forecast_archives").fetchone()[0] == 1
    assert client.get("/api/operations/alerts?field_id=2&limit=1").json()["alerts"] == []
    assert client.get("/api/operations/alerts?field_id=1&limit=1").json()["alerts"][0]["factor"] == "frost"


def test_failed_update_keeps_last_success_and_expired_data_are_not_current(provider, monkeypatch):
    client = TestClient(main.app)
    start = client.post("/api/fields/1/refresh").json()["forecast_updated_at"]
    provider["status"] = 401
    error = client.post("/api/fields/1/refresh")
    assert error.status_code == 503
    field = client.get("/api/dashboard").json()["fields"][0]
    assert "401" in field["weather_error"]
    assert "MOCK_TOKEN_NOT_FOR_EXPORT" not in str(field)
    assert field["forecast_state"] == "fresh" and field["forecast_updated_at"] == start

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(minutes=11)

    monkeypatch.setenv("AGRORADAR_WEATHER_STALE_MINUTES", "10")
    monkeypatch.setattr(weather_store, "datetime", Later)
    stale = client.get("/api/dashboard").json()["fields"][0]
    assert stale["forecast_state"] == "stale" and stale["forecast_updated_at"] == start
    assert stale["risk"]["level"] == "unknown"
    assert stale["forecast"]["points"] == [] and stale["weather"]["temperature_c"] is None
    assert "устарел" in client.get("/api/reports/field/1").text
    assert len(client.get("/api/operations/fields/1/weather-snapshots").json()["entries"]) == 1
    assert client.get("/api/operations/alerts?status=open").json()["alerts"]
    assert len(provider["calls"]) == 4


@pytest.mark.asyncio
async def test_twenty_parallel_reads_use_one_provider_pair_and_one_snapshot(provider):
    field = main.find_field(1)
    results = await asyncio.gather(*(main.compose_field(field) for _ in range(20)))
    assert all(f["forecast_state"] == "fresh" for f in results)
    assert sorted(provider["calls"]) == ["forecast", "weather"]
    assert weather_store.budget()["daily_used"] == 2
    assert len(monitoring.weather_snapshots(1)["entries"]) == 1
    await main.compose_field(field)
    assert len(provider["calls"]) == 2
    assert len(monitoring.weather_snapshots(1)["entries"]) == 1


def test_retries_obey_persistent_budget_and_never_look_like_a_forecast(provider, monkeypatch):
    client = TestClient(main.app)
    provider["status"] = 429
    monkeypatch.setenv("AGRORADAR_WEATHER_DAILY_LIMIT", "3")
    result = client.post("/api/fields/1/refresh")
    assert result.status_code == 503
    main._CACHE.clear()
    assert client.post("/api/fields/2/refresh").status_code == 503
    assert len(provider["calls"]) == 3
    status = client.get("/api/operations/monitor").json()
    assert status["enabled"] is False
    assert status["budget"]["daily_limit"] == status["budget"]["daily_used"] == 3
    assert status["budget"]["minute_used"] == 3
    assert client.get("/api/dashboard").json()["degraded_count"] == 4
    assert monitoring.weather_snapshots(1)["entries"] == []


def test_manual_batch_is_bounded_and_uses_the_same_archive(provider, monkeypatch):
    monkeypatch.setenv("AGRORADAR_MONITOR_BATCH", "2")
    with TestClient(main.app) as client:
        before = client.get("/api/operations/monitor").json()["processed_fields"]
        assert client.post("/api/operations/monitor/refresh").status_code == 202
        for _ in range(100):
            progress = client.get("/api/operations/monitor").json()
            if progress["processed_fields"] > before:
                break
            time.sleep(.02)
        assert progress["processed_fields"] == before + 2
        assert progress["degraded_fields"] == 0
        assert len(provider["calls"]) == 4
        assert client.get("/api/dashboard").json()["degraded_count"] == 2
        with monitoring.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM weather_snapshots").fetchone()[0] == 2


def test_changed_coordinates_cannot_reuse_old_weather(provider):
    client = TestClient(main.app)
    assert client.post("/api/fields/1/refresh").status_code == 200
    field = main.find_field(1)
    field["lat"] += 0.1
    assert main.weather_overview([field])[0]["forecast_state"] == "unavailable"
    assert len(provider["calls"]) == 2


def test_retention_and_minute_limit_are_configurable(provider, monkeypatch):
    client = TestClient(main.app)
    monkeypatch.setenv("AGRORADAR_WEATHER_MINUTE_LIMIT", "2")
    assert client.post("/api/fields/1/refresh").status_code == 200
    assert client.post("/api/fields/2/refresh").status_code == 503
    assert len(provider["calls"]) == 2
    with monitoring.connection() as conn:
        conn.execute("""INSERT INTO weather_snapshots
           (field_id, received_at, period_from, period_to, source, rules_version,
            lat, lon, weather_json, forecast_json, risk_json)
           SELECT field_id, datetime('now','-15 days'), period_from, period_to,
                  source, rules_version, lat, lon, weather_json, forecast_json, risk_json
           FROM weather_snapshots WHERE field_id=1""")
    monkeypatch.setenv("AGRORADAR_WEATHER_MINUTE_LIMIT", "4")
    monkeypatch.setenv("AGRORADAR_WEATHER_RETENTION_DAYS", "7")
    assert client.post("/api/fields/2/refresh").status_code == 200
    archive = monitoring.weather_snapshots(1)
    assert archive["retention_days"] == 7
    assert len(archive["entries"]) == 1


@pytest.mark.slow
def test_monitor_500_fields_in_ten_bounded_batches_without_external_traffic(provider, monkeypatch):
    """Measure the local client, scheduler and persistence only, never provider throughput."""
    from app import field_store
    monkeypatch.setenv("AGRORADAR_MONITOR_BATCH", "50")
    monkeypatch.setenv("AGRORADAR_WEATHER_MINUTE_LIMIT", "1000")
    monkeypatch.setenv("AGRORADAR_WEATHER_DAILY_LIMIT", "1000")
    with monitoring.connection() as conn:
        for i in range(5, 501):
            field_store.insert_field(conn, dict(id=i, name=f"Демо {i}", kind="demo",
                                                lat=50 + i / 1000, lon=37.1, crop="Соя", area_ha=100))
        conn.execute("UPDATE field_schema SET next_id=501")
    with TestClient(main.app) as client:
        before = client.get("/api/operations/monitor").json()["processed_fields"]
        started = time.monotonic()
        for batch in range(1, 11):
            assert client.post("/api/operations/monitor/refresh").json()["queued"]
            target = before + batch * 50
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                status = client.get("/api/operations/monitor").json()
                assert not status["last_error"]
                if not status["running"] and status["processed_fields"] == target:
                    break
                time.sleep(.05)
            assert status["processed_fields"] == target
            assert status["degraded_fields"] == 0
        elapsed = time.monotonic() - started
        assert status["budget"]["daily_used"] == 1000
        with monitoring.connection() as conn:
            assert conn.execute("SELECT COUNT(DISTINCT field_id) FROM weather_snapshots").fetchone()[0] == 500
        overview = client.get("/api/dashboard").json()
        assert overview["count"] == 500 and overview["degraded_count"] == 0
        assert len(provider["calls"]) == 1000
        print(f"MOCK_WEATHER_500: 500 fields, 10 batches, 1000 simulated calls, {elapsed:.3f}s")
