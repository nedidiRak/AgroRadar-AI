"""Management rollups, authorized exports, and isolation of the demo generator."""
import csv
import io
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from contextlib import closing

from fastapi.testclient import TestClient

from app import main, monitoring


def setup_history(client):
    def post(url, **values):
        r = client.post("/api/"+url, json=values)
        assert r.status_code == 201, r.text
        return r.json()

    sid = post("fields/1/seasons",year=2025,crop="Ячмень",responsible="Петров",actual_yield=0)["season"]["id"]
    task = post("operations/tasks", field_id=1, season_id=sid, assigned_to="Петров", title="Осмотр участка",
                action="Проверить кромку", due_date="2025-05-10")["task"]["id"]
    post("operations/tasks",field_id=1,season_id=sid,title="Повторный обход",action="Проверить растения",
         assigned_to="Петров",due_date="2025-05-14")
    assert client.put(f"/api/operations/tasks/{task}",json={"status":"done","completion_note":"=1+1"}).status_code==200
    record = dict(field_id=1,season_id=sid,kind="planned",observed_at="2025-05-10T09:00:00+03:00")
    visit = post("inspections",**record,client_id="farm-test-1",task_id=task,comment="<b>Обследовано</b>",
                 status="completed",follow_up=True)["inspection"]["id"]
    post("inspections",**record,client_id="farm-test-2",comment="Скрытый черновик")
    post("works",field_id=1,season_id=sid,kind="irrigation",worked_on="2025-05-11",result="Участок полит")
    post("fields/1/observations",season_id=sid,text="Рост",observed_on="2025-05-12")
    return sid, visit


def test_reports_real_data_csv_and_archives():
    client = TestClient(main.app)
    sid, visit = setup_history(client)
    root="/api/reports/v5/"
    for name,expected in [("farm","Сводка"),("passport","Рост"),("rotation","Ячмень"),
                          ("tasks","Осмотр участка"),("works","Участок полит"),("season","Участок полит"),
                          ("inspection","Обследовано")]:
        params = {} if name=="farm" else {"field_id":1}
        if name=="season":
            params["season_id"]=sid
        if name=="inspection":
            params["inspection_id"]=visit
        response = client.get(root+name,params=params)
        assert response.status_code==200 and expected in response.text and "Сформировано" in response.text
        assert "<b>Обследовано</b>" not in response.text
        data = client.get(root+name,params={**params,"format":"csv"})
        assert data.content.startswith(b"\xef\xbb\xbf") and expected in data.text
        if name=="tasks":
            assert "'=1+1" in data.text and "Повторный обход" not in data.text
    assert client.get(root+"season?field_id=2&season_id="+str(sid)).status_code==404
    assert client.get(root+"inspection?inspection_id=2").status_code==404
    assert client.put("/api/fields/1/archive",json={"archived":True}).status_code==200
    assert "Ячмень" in client.get(root+"passport?field_id=1").text


def test_research_export_excludes_drafts_and_preserves_links():
    client = TestClient(main.app)
    sid, visit = setup_history(client)
    with monitoring.connection() as db:
        for i in range(45):
            moment=f"2025-05-10T13:{i:02d}:00+00:00"
            db.execute("INSERT INTO weather_snapshots(field_id,received_at,period_from,period_to,source,"
                       "rules_version,lat,lon,weather_json,forecast_json,risk_json)"
                       " VALUES(1,?,?,?,'openweather_forecast_3h','unit-test',0,0,'{}','{}','{}')",
                       (moment,moment,moment))
    result = client.get("/api/reports/v5/research?field_id=1")
    assert result.status_code==200 and "Скрытый черновик" not in result.text
    assert all(v not in result.text for v in ("initial_hash","client_id","author_id","last_hash"))
    records = list(csv.DictReader(io.StringIO(result.content.decode("utf-8-sig")),delimiter=";"))
    assert len([r for r in records if r["Сущность"]=="Прогноз" and r["Версия правил"]=="unit-test"])==45
    visits=[r for r in records if r["Сущность"]=="Осмотр"]
    assert len(visits)==1 and visits[0]["ID"]==str(visit) and visits[0]["Сезон"]==str(sid)
    assert visits[0]["Задание"]=="1"
    assert len(client.get("/api/reports/v5/research?field_id=2").text.splitlines())==1


def test_overview_selection_and_real_counts():
    client = TestClient(main.app)
    setup_history(client)
    url="/api/operations/overview"
    d = client.get(url,params={"field_id":1,"crop":"Ячмень","year":2025}).json()
    assert d["totals"]==dict(fields=1,area_ha=124,active=1,alert=0,no_forecast=1,
                             tasks=1,overdue=1,inspections=1,follow_up=1)
    assert d["distribution"]=={"Ячмень":1} and d["recent"][0]["label"]=="Орошение"
    assert client.get(url+"?year=2024").json()["fields"]==[]
    assert client.get(url,params={"responsible":"Петров"}).json()["totals"]["tasks"]==1
    assert client.get(url+"?date_from=2025-05-11").json()["totals"]["inspections"]==0
    assert client.get(url+"?date_from=2025-07-01&date_to=2025-06-30").status_code==422
    assert client.get(url,params={"risk":d["fields"][0]["risk"],"field_id":1}).json()["totals"]["fields"]==1


def test_demo_is_separate_and_rejects_reuse(tmp_path):
    path = tmp_path / "demo"
    live = tmp_path / "live"
    command = [sys.executable,str(Path(__file__).resolve().parents[1]/"demo_farm.py"),str(path)]
    env = dict(os.environ,AGRORADAR_DATA_DIR=str(live),PYTHONUTF8="1")
    subprocess.run(command,env=env,check=True,stdout=subprocess.DEVNULL)
    assert not live.exists()
    with closing(sqlite3.connect(path/"monitoring.sqlite3")) as db:
        for table,count in [("fields",20),("field_seasons",40),("field_tasks",20),("alerts",6),
                            ("field_inspections",8),("agricultural_operations",20)]:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]==count
        assert db.execute("SELECT COUNT(*) FROM fields WHERE kind!='demo'").fetchone()[0]==0
    before={p.name:p.read_bytes() for p in path.iterdir() if p.is_file()}
    assert subprocess.run(command,env=env,capture_output=True).returncode!=0
    assert before=={p.name:p.read_bytes() for p in path.iterdir() if p.is_file()}
