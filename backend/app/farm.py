"""Management indicators and printable reports. Reads never refresh a provider."""
from __future__ import annotations

import csv
import html
import io
import json
from collections import Counter, defaultdict
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from . import field_store, monitoring
from .inspections import ensure_inspections
from .operations_tasks import ensure_tasks
from .reports import _csv_response, _csv_safe

router = APIRouter(prefix="/api", tags=["Хозяйство и отчёты"])
WORK = dict(tillage="Обработка почвы", sowing="Посев", fertilizing="Внесение удобрений",
            irrigation="Орошение", treatment="Обработка растений", inspection="Обследование",
            harvest="Уборка урожая", other="Прочее")
KIND = dict(planned="Плановое", frost="После заморозков", rain="После осадков", drought="После засухи",
            wind="После ветра", disease="Признаки заболеваний", pests="Вредители", growth="Развитие растений",
            preharvest="Перед уборкой", other="Прочее")
TITLES = dict(passport="Паспорт поля", season="Отчёт за сезон", rotation="Севооборот",
              inspection="Полевое обследование", tasks="Выполненные задания", works="Журнал работ",
              farm="Сводка по хозяйству", research="Выгрузка для исследования")
RISK = dict(high="Высокий", medium="Умеренный", low="Низкий", unknown="Нет данных")
STATE = dict(fresh="Актуальный", stale="Устарел", unavailable="Недоступен", demo="Демо")


def _prepare(db):
    field_store.ensure_fields(db)
    ensure_tasks(db)
    ensure_inspections(db)


def _records(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def _index(rows, key="field_id"):
    result = defaultdict(list)
    for row in rows:
        result[row[key]].append(row)
    return result


@router.get("/operations/overview")
def overview(field_id: int | None = None, crop: str = "", year: int | None = None,
             risk: Literal["", "unknown", "low", "medium", "high"] = "", responsible: str = "",
             date_from: date | None = None, date_to: date | None = None):
    """The period limits activities. Inventory, forecasts and warnings describe now."""
    from .main import weather_overview

    if date_from and date_to and date_to < date_from:
        raise HTTPException(422, "Конец периода указан раньше начала.")
    start, end = str(date_from or date.min), str(date_to or date.max)
    with monitoring.connection() as db:
        _prepare(db)
        db.execute("BEGIN")
        fields = _records(db, "SELECT id,name,crop,area_ha,lat,lon,kind,crop_id,crop_stage_code,"
                              "growth_stage FROM fields WHERE archived=0 ORDER BY name")
        seasons = _index(_records(db, "SELECT * FROM field_seasons ORDER BY year DESC, id DESC"))
        alerts = {r[0] for r in db.execute("SELECT DISTINCT field_id FROM alerts WHERE status!='resolved'")}
        tasks = _index(_records(db, "SELECT field_id,season_id,status,assigned_to,due_date,created_at,"
                                    "completed_at FROM field_tasks"))
        inspections = _index(_records(db, "SELECT field_id,season_id,follow_up,author,observed_at "
                                          "FROM field_inspections WHERE status='completed' "
                                          "ORDER BY julianday(observed_at) DESC, id DESC"))
        works = _index(_records(db, "SELECT id,field_id,season_id,kind,responsible,worked_on,result "
                                    "FROM agricultural_operations ORDER BY worked_on DESC,id DESC"))
    weather = {f["id"]: f for f in weather_overview([f for f in fields if not field_id or f["id"] == field_id])}
    crops, people, years = set(), set(), set()
    distribution = Counter()
    today = date.today().isoformat()
    result, recent = [], []
    for field in fields:
        fid = field["id"]
        ss = seasons[fid]
        years.update(s["year"] for s in ss if s["year"] is not None)
        crops.update([field["crop"], *(s["crop"] for s in ss)])
        for entries, key in [(ss, "responsible"), (tasks[fid], "assigned_to"),
                             (inspections[fid], "author"), (works[fid], "responsible")]:
            people.update(row[key] for row in entries if row[key])
        if fid not in weather:
            continue
        forecast = weather[fid]
        level = forecast["risk"]["level"]
        if risk and risk != level:
            continue
        chosen = [s for s in ss if (s["year"] == year if year else s["status"] == "active")]
        if year and not chosen:
            continue
        if crop and year:
            chosen = [s for s in chosen if s["crop"] == crop]
            if not chosen:
                continue
        current = chosen[0] if chosen else {}
        culture = current.get("crop") or field["crop"]
        if crop and crop != culture:
            continue
        ids = {s["id"] for s in chosen}

        def matches(row, person, timestamp):
            return ((not year or row["season_id"] in ids)
                    and (not responsible or row[person] == responsible)
                    and start <= timestamp[:10] <= end)

        jobs = [t for t in tasks[fid] if t["status"] in ("planned", "accepted", "in_progress")
                and matches(t, "assigned_to", t["due_date"] or t["created_at"])]
        visits = [v for v in inspections[fid] if matches(v, "author", v["observed_at"])]
        activities = [w for w in works[fid] if matches(w, "responsible", w["worked_on"])]
        if responsible and not any(s["responsible"] == responsible for s in chosen) and not (jobs or visits or activities):
            continue
        distribution[culture] += 1
        recent.extend(dict(w, name=field["name"], label=WORK[w["kind"]]) for w in activities[:8])
        result.append(dict(id=fid, name=field["name"], crop=culture, area_ha=field["area_ha"],
                           demo=field["kind"] == "demo", risk=level, alert=fid in alerts,
                           forecast=forecast.get("forecast_state", "unavailable"),
                           year=current.get("year"), status=current.get("status"),
                           responsible=current.get("responsible"), tasks=len(jobs),
                           overdue=sum(bool(t["due_date"] and t["due_date"] < today) for t in jobs),
                           inspections=len(visits), follow_up=bool(visits and visits[0]["follow_up"])))
    totals = {key: sum(r[key] for r in result) for key in ("tasks", "overdue", "inspections", "alert", "follow_up")}
    totals.update(fields=len(result), area_ha=round(sum(r["area_ha"] for r in result), 2),
                  no_forecast=sum(r["forecast"] != "fresh" for r in result),
                  active=sum(r["status"] == "active" for r in result))
    return dict(fields=result, totals=totals, distribution=distribution,
                recent=sorted(recent, key=lambda w: (w["worked_on"], w["id"]), reverse=True)[:8],
                options=dict(crops=sorted(c for c in crops if c), years=sorted(years, reverse=True),
                             people=sorted(people)), generated_at=monitoring.timestamp())


def _table(title, headers, rows):
    return title, headers, list(rows)


def _pairs(title, record, questions):
    return _table(title, ["Показатель", "Значение"], [[label, record.get(key)] for key, label in questions])


def _bool(value):
    return None if value is None else ("Да" if value else "Нет")


def _field_reports(db, kind, field_id, season_id, inspection_id):
    visit = None
    if kind == "inspection":
        visit = db.execute("SELECT * FROM field_inspections WHERE id=? AND status='completed'", (inspection_id,)).fetchone()
        if not visit or (field_id is not None and field_id != visit["field_id"]):
            raise HTTPException(404, "Завершённое обследование не найдено.")
        visit = dict(visit)
        field_id, season_id = visit["field_id"], visit["season_id"]
    if field_id is None:
        raise HTTPException(422, "Выберите поле.")
    fields = field_store.rows(db, field_id=field_id, include_archived=True, geometry=True)
    if not fields:
        raise HTTPException(404, "Поле не найдено.")
    f = fields[0]
    subtitle = f"№ {field_id} · {f['name']}"
    if f.get("archived"):
        subtitle += " · Архив"
    if f.get("kind") == "demo":
        subtitle += " · ДЕМО"
    seasons = _records(db, "SELECT * FROM field_seasons WHERE field_id=? ORDER BY year DESC,id DESC", (field_id,))
    season = next((s for s in seasons if s["id"] == season_id), None)
    if (season_id is not None or kind == "season") and not season:
        raise HTTPException(404, "Сезон для выбранного поля не найден.")
    if season:
        subtitle += f" · {season['year']} · {season['crop']}"
    where, params = ("field_id=? AND season_id=?", (field_id, season_id)) if season else ("field_id=?", (field_id,))
    blocks = []
    if kind == "passport":
        f.update(irrigated=_bool(f.get("irrigated")), status="Архив" if f.get("archived") else "Действующее")
        blocks.append(_pairs("Участок", f, [
            ("status","Статус"), ("registered_at","Зарегистрирован"), ("farm","Хозяйство"),
            ("area_ha","Площадь, га"), ("lat","Широта"), ("lon","Долгота"), ("soil_type","Почва"),
            ("irrigated","Орошение"), ("crop","Культура"), ("sowing_date","Посев"),
            ("growth_stage","Фаза"), ("description","Особенности"), ("notes","Примечания")]))
        blocks.append(_table("Сохранённый контур WGS84", ["Долгота", "Широта"], f.get("coordinates") or []))
    if kind in ("rotation", "passport", "season"):
        blocks.append(_table("История культур" if not season else "Сезон",
            ["Год","Культура","Сорт","Посев","Уборка, план","Уборка, факт","План, т/га","Факт, т/га","Статус"],
            [[s["year"],s["crop"],s["variety"],s["sowing_date"],s["planned_harvest_date"],s["harvest_date"],
              s["planned_yield"],s["actual_yield"],"Завершён" if s["status"]=="completed" else "Открыт"]
             for s in ([season] if season else seasons)]))
        if season:
            blocks.append(_pairs("Агрономические сведения", season, [
                ("previous_crop","Предшественник"), ("growth_stage","Фаза развития"), ("responsible","Ответственный")]))
    if kind in ("passport", "season"):
        blocks.append(_table("Наблюдения", ["Дата","Автор","Запись"],
            db.execute(f"SELECT observed_on,author,text FROM field_observations WHERE {where} ORDER BY observed_on", params)))
        blocks.append(_table("Завершённые обследования", ["Дата","Автор","Тип","Комментарий","Повторный осмотр"],
            [[v[0],v[1],KIND[v[2]],v[3],_bool(v[4])] for v in db.execute(
                f"SELECT observed_at,author,kind,comment,follow_up FROM field_inspections WHERE {where} "
                "AND status='completed' ORDER BY observed_at", params)]))
    if kind in ("tasks", "season"):
        blocks.append(_table("Выполненные задания", ["№","Задание","Сезон №","Ответственный","Срок","Закрыто","Результат"],
            db.execute(f"SELECT id,title,season_id,assigned_to,due_date,completed_at,completion_note FROM field_tasks "
                       f"WHERE {where} AND status='done' ORDER BY completed_at", params)))
    if kind in ("works", "season"):
        blocks.append(_table("Выполненные работы", ["Дата","Работа","Сезон №","Исполнитель","Га","Результат","Ресурсы","Примечание"],
            [[w[0],WORK[w[1]],*w[2:]] for w in db.execute(f"SELECT worked_on,kind,season_id,responsible,area_ha,"
                f"result,resources,comment FROM agricultural_operations WHERE {where} ORDER BY worked_on", params)]))
    if visit:
        visit.update(follow_up=_bool(visit["follow_up"]), kind=KIND[visit["kind"]])
        blocks.append(_pairs("Результаты осмотра", visit, [
            ("id","№ обследования"), ("kind","Тип"), ("observed_at","Время"), ("author","Автор"),
            ("task_id","№ задания"), ("alert_id","№ предупреждения"), ("plant_state","Состояние растений"),
            ("growth_stage","Фаза"), ("disease","Признаки заболеваний"), ("pests","Вредители"),
            ("weeds","Сорняки"), ("soil","Почва"), ("drought","Недостаток влаги"),
            ("waterlogging","Переувлажнение"), ("temperature_damage","Температурные повреждения"),
            ("affected_ha","Затронутая площадь, га"), ("comment","Комментарий"), ("follow_up","Повторный осмотр")]))
        blocks.append(_table("Фотографии", ["№","Загружено","Описание"],
            db.execute("SELECT id,created_at,description FROM inspection_photos WHERE inspection_id=?", (inspection_id,))))
    return subtitle, blocks


def _farm_report(data):
    t = data["totals"]
    subtitle = "Действующие участки · на дату формирования"
    if any(f["demo"] for f in data["fields"]):
        subtitle += " · есть ДЕМО"
    blocks = [_pairs("Сводка", t, [("fields","Полей"), ("area_ha","Площадь, га"),
        ("active","С активным сезоном"), ("alert","С предупреждениями"), ("no_forecast","Без актуального прогноза"),
        ("tasks","Открытых заданий"), ("overdue","Просрочено"), ("inspections","Завершённых осмотров"),
        ("follow_up","Требуют повторного осмотра")]),
        _table("Участки", ["Поле","Культура","Га","Сезон","Риск","Прогноз","Задания","Просрочено","Повторить осмотр"],
               [[("ДЕМО · " if f["demo"] else "")+f["name"],f["crop"],f["area_ha"],f["year"],RISK[f["risk"]],
                 STATE[f["forecast"]],f["tasks"],f["overdue"],_bool(f["follow_up"])] for f in data["fields"]])]
    return subtitle, blocks


# Columns and table identifiers below are a closed server-side list.
_SERIES = [
    ("Прогноз", "weather_snapshots", "received_at"),
    ("Предупреждение", "alerts", "first_seen"),
    ("Наблюдение", "field_observations", "observed_on"),
    ("Осмотр", "field_inspections", "observed_at"),
    ("Сезон", "field_seasons", "created_at"),
    ("Работа", "agricultural_operations", "worked_on"),
]


def _research(field_id, generated):
    """Stream bounded batches. Never hold a SQLite reader across a slow client write."""
    with monitoring.connection() as db:
        _prepare(db)
        upper = {table: db.execute(f"SELECT max(rowid) FROM {table}").fetchone()[0] or 0
                 for _, table, _ in _SERIES}
        demos = {r[0] for r in db.execute("SELECT id FROM fields WHERE kind='demo'")}

    def stream():
        yield "\ufeffСформировано UTC;Сущность;ID;Поле;Сезон;Дата события;Предупреждение;Задание;Источник;" \
              "Версия правил;Начало прогноза;Конец прогноза;Демонстрационное поле;Данные JSON\r\n"
        for entity, table, time_key in _SERIES:
            sql = f"SELECT rowid AS cursor_id,* FROM {table} WHERE rowid>? AND rowid<=?"
            params = [upper[table]]
            if field_id is not None:
                sql += " AND field_id=?"
                params.append(field_id)
            if table == "field_inspections":
                sql += " AND status='completed'"
            cursor = 0
            while cursor < upper[table]:
                with monitoring.connection() as db:
                    items = _records(db, sql+" ORDER BY rowid LIMIT 32", (cursor, *params))
                if not items:
                    break
                out = io.StringIO(newline="")
                writer = csv.writer(out, delimiter=";")
                for item in items:
                    cursor = item.pop("cursor_id")
                    for key in ("initial_hash", "last_hash", "client_id", "author_id", "extra_json"):
                        item.pop(key, None)
                    for key in ("weather_json", "forecast_json", "risk_json"):
                        if key in item:
                            try:
                                item[key] = json.loads(item[key])
                            except (ValueError, TypeError):
                                item["invalid_json"] = True
                    row = [generated, entity, item["id"], item["field_id"], item.get("season_id"), item.get(time_key),
                           item["id"] if table=="alerts" else item.get("alert_id"), item.get("task_id"),
                           item.get("source","Ввод пользователя"), item.get("rules_version"),
                           item.get("period_from"), item.get("period_to"), _bool(item["field_id"] in demos),
                           json.dumps(item, ensure_ascii=False, separators=(",",":"))]
                    writer.writerow([_csv_safe(v) for v in row])
                yield out.getvalue()

    return StreamingResponse(stream(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition":'attachment; filename="agro-research.csv"'})


def _html(title, subtitle, blocks, generated):
    def h(value):
        return html.escape(str(value)) if value is not None and value != "" else "—"
    sections = []
    for heading, headers, rows in blocks:
        head = "".join(f"<th>{h(label)}</th>" for label in headers)
        body = "".join("<tr>"+"".join(f"<td>{h(cell)}</td>" for cell in row)+"</tr>" for row in rows)
        sections.append(f"<h2>{h(heading)}</h2>" + (f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
                                                     if body else "<p>Нет записей</p>"))
    return HTMLResponse(f"""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{h(title)} · AgroRadar AI</title>
<style>body{{margin:32px auto;padding:0 16px;max-width:1060px;font:15px/1.5 system-ui;color:#162f27}}
header{{border-bottom:3px solid #157453;padding:14px 0}}h1{{line-height:1.15;margin:8px 0}}h2{{font-size:18px;color:#156447;margin:24px 0 8px;break-after:avoid}}
button{{background:#126749;border:0;color:white;border-radius:8px;padding:12px 20px;cursor:pointer}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{overflow-wrap:anywhere;border:1px solid #ccdad4;padding:8px;text-align:left;vertical-align:top;white-space:pre-wrap}}
th{{background:#edf5f0}}small,footer{{color:#456557}}footer{{margin-top:24px;font-size:12px}}tr{{break-inside:avoid}}
@media print{{button{{display:none}}body{{margin:0;padding:0}}table{{font-size:9pt}}td,th{{padding:4pt}}@page{{size:A4;margin:13mm}}}}</style>
<button onclick="window.print()">Печать / Сохранить в PDF</button><header><small>AGRORADAR AI · 5.0</small>
<h1>{h(title)}</h1>{h(subtitle)}<br><small>Сформировано {h(generated)} UTC</small></header>
{''.join(sections)}<footer>Прочерк означает отсутствие данных. Прогнозы требуют проверки на месте.
Признаки, отмеченные при осмотре, не подтверждают диагноз.</footer></html>""",
        headers={"Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"})


@router.get("/reports/v5/{kind}")
def report(request: Request, kind: str, field_id: int | None = None, season_id: int | None = None,
           inspection_id: int | None = None, format: Literal["html","csv"]="html"):
    if kind not in TITLES:
        raise HTTPException(404, "Неизвестный отчёт.")
    if kind == "research" and request.state.agro_user["role"] not in ("admin","manager"):
        raise HTTPException(403, "Выгрузка доступна руководителю и администратору.")
    generated, title = monitoring.timestamp(), TITLES[kind]
    if kind == "research":
        return _research(field_id, generated)
    if kind == "farm":
        subtitle, blocks = _farm_report(overview(field_id=field_id))
    else:
        with monitoring.connection() as db:
            _prepare(db)
            db.execute("BEGIN")
            subtitle, blocks = _field_reports(db, kind, field_id, season_id, inspection_id)
    if format == "csv":
        rows = [[title,subtitle],["Сформировано (UTC)",generated]]
        for heading, headers, data in blocks:
            rows.extend([[],[heading],headers,*data])
        return _csv_response(rows, f"agro-{kind}.csv")
    return _html(title, subtitle, blocks, generated)
