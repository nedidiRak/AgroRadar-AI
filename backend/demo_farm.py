"""Generate an isolated, visibly synthetic training farm. Never import into a live DB."""
from __future__ import annotations

import argparse
import json
import os
import secrets
from datetime import date, timedelta
from pathlib import Path

CROPS = ("Ячмень", "Подсолнечник", "Соя", "Кукуруза", "Озимая пшеница")
STAFF = {"demo_north": "agronomist", "demo_south": "agronomist", "demo_lead": "manager", "demo_read": "viewer"}


def sample_fields(count: int):
    for i in range(count):
        y, x = divmod(i, 5 if count <= 25 else 25)
        lat, lon = 50.54 + y * .025, 36.41 + x * .027
        dx, dy = .010 + (i % 3) * .002, .008 + (i % 4) * .002
        yield dict(id=i+1, name=f"ДЕМО · Участок {i+1:03d}", kind="demo",
                   farm="ДЕМО · Учебное хозяйство", crop=CROPS[i % 5], irrigated=i % 4 == 2,
                   soil_type="Чернозём", description="Синтетические данные для обучения.",
                   coordinates=[[lon,lat],[lon+dx,lat],[lon+dx,lat+dy],[lon,lat+dy],[lon,lat]],
                   observations=[])


def generate(root: Path, count: int, *, serve: bool = False) -> dict[str, str]:
    # Only the standalone process calls this function. Do not silently reuse a
    # configured deployment, its API keys, administrator password or existing path.
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ.update(AGRORADAR_DATA_DIR=str(root), AGRORADAR_AUTO_MONITOR="0",
                      AGRORADAR_ADMIN_PASSWORD="", OPENWEATHER_API_KEY="", DEEPSEEK_API_KEY="",
                      VITE_YANDEX_MAPS_API_KEY="", AGRORADAR_WATER_CONTEXT="0",
                      AGRORADAR_WIFI_DEMO="1" if serve else "0", AGRORADAR_EXPERT_PORTABLE="1",
                      AGRORADAR_SECURE_COOKIES="0", AGRORADAR_WIFI_IPS="",
                      AGRORADAR_FRONTEND_DIST=str(Path(__file__).resolve().parents[1]/"frontend"/"dist"))
    from app import auth, main, monitoring
    from app.farm import _prepare
    from app.field_store import insert
    from app.operations_tasks import _record

    if any(p.parent.resolve() != root for p in (auth.USERS_FILE, auth.PASSWORD_FILE,
                                                main.CATALOG_FILE, monitoring.DATABASE_FILE)):
        raise RuntimeError("Данные приложения уже загружены. Запустите демо отдельной командой.")
    main.CATALOG_FILE.write_text(json.dumps({"version":1,"next_id":count+1,"fields":list(sample_fields(count))},
                                           ensure_ascii=False), encoding="utf-8")
    credentials = {"admin":auth.admin_password()}
    users = {}
    for login, role in STAFF.items():
        credentials[login] = secrets.token_urlsafe(16)
        account = auth.create_user(auth.ViewerCreate(username=login, role=role, password=credentials[login]))
        users[login] = account["user"]["account_id"]

    today = date.today()
    now = monitoring.timestamp()
    with monitoring.connection() as db:
        _prepare(db)
        db.execute("BEGIN IMMEDIATE")
        for idx in range(min(count, 20)):
            fid = idx+1
            name = f"ДЕМО · Участок {fid:03d}"
            login = "demo_north" if idx % 2 == 0 else "demo_south"
            prior = CROPS[(idx-1) % 5]
            insert(db, "field_seasons", dict(field_id=fid, year=today.year-1, crop=prior,
                actual_yield=round(2.1+.2*(idx%7),1), status="completed", created_at=now,
                responsible=login, harvest_date=f"{today.year-1}-09-10"))
            season_id = insert(db, "field_seasons", dict(field_id=fid, year=today.year, crop=CROPS[idx%5],
                previous_crop=prior, variety=f"Демо {fid}", planned_yield=3.5, status="active",
                created_at=now, responsible=login))
            alert_id = None
            if idx < 6:
                alert_id = insert(db, "alerts", dict(field_id=fid, field_name=name, factor="frost",
                    title="ДЕМО · Возможны заморозки", severity="high" if idx%2 else "medium",
                    reason="Учебный сценарий, синтетические данные", action="Осмотреть низину",
                    source="demo", first_seen=now, last_seen=now))
            state = ("planned","accepted","in_progress","done","cancelled")[idx%5]
            task_id = insert(db,"field_tasks",dict(field_id=fid,field_name=name,season_id=season_id,
                title=f"ДЕМО · Осмотр участка {fid}",action="Проверить состояние посевов в низине.",
                assigned_to=login,assignee_id=users[login],work_type="Обследование",priority="high" if alert_id else "normal",
                due_date=(today+timedelta(days=(idx%4)-1)).isoformat(),alert_id=alert_id,created_by="admin",
                created_at=now,updated_at=now))
            _record(db, task_id, {"username":"admin","account_id":"admin"}, "created")
            if state != "planned":
                done = state == "done"
                actor = "admin" if state=="cancelled" else login
                db.execute("UPDATE field_tasks SET status=?,completion_note=?,completed_at=? WHERE id=?",
                           (state, "ДЕМО · Участок осмотрен" if done else "", now if done else None, task_id))
                _record(db, task_id, {"username":actor,"account_id":users.get(actor,"admin")}, state)
            if state in ("done","in_progress"):
                insert(db, "field_inspections", dict(field_id=fid,season_id=season_id,task_id=task_id,
                    alert_id=alert_id,author=login,author_id=users[login],observed_at=now,
                    kind="frost" if alert_id else "planned",status="completed",plant_state="ДЕМО · Удовлетворительное",
                    comment="ДЕМО · Осмотр по диагонали участка",follow_up=state=="in_progress",
                    created_at=now,updated_at=now,client_id=f"demo-visit-{fid}",initial_hash="demo",last_hash="demo"))
            insert(db,"agricultural_operations",dict(field_id=fid,season_id=season_id,kind="tillage",
                worked_on=(today-timedelta(days=idx%6)).isoformat(),responsible=login,area_ha=3.5,
                comment="ДЕМО · Первая очередь",result="ДЕМО · Обработка завершена",author=login,
                author_id=users[login],created_at=now))
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Нарушена целостность демонстрационной базы.")
    return credentials


def main():
    parser = argparse.ArgumentParser(description="ДЕМО · Отдельная учебная база AgroRadar AI 5.0")
    parser.add_argument("directory",type=Path,help="Новый каталог. Существующий не изменяется.")
    parser.add_argument("--serve", action="store_true",help="Сразу запустить локальный демонстрационный сервер")
    parser.add_argument("--port",type=int,default=8095)
    parser.add_argument("--scale-test",action="store_true",help="500 синтетических полей для проверки интерфейса")
    args = parser.parse_args()
    root = args.directory.resolve()
    try:
        logins = generate(root, 500 if args.scale_test else 20, serve=args.serve)
    except FileExistsError:
        parser.error("Каталог уже существует. Укажите другой путь для новой демонстрации.")
    print("ДЕМО · Все данные синтетические. Локальная папка",root)
    print("Временные пароли показаны один раз. Не пересылайте их.")
    for name,password in logins.items():
        print(name, password, flush=True)
    if args.serve:
        import uvicorn
        from app.main import app

        print(f"ДЕМО · http://127.0.0.1:{args.port}/",flush=True)
        uvicorn.run(app,host="127.0.0.1",port=args.port)


if __name__ == "__main__":
    main()
