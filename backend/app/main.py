"""AgroRadar AI — field geodata + cached OpenWeather observations/forecast.

The four bundled fields are fictional examples. Their polygons are GENERATED examples,
not surveyed cadastral boundaries. Replace the GeoJSON before production use.
"""
import asyncio
import hashlib
import json
import logging
import sqlite3
import math
import os
import time
import threading
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware

load_dotenv(Path(__file__).resolve().parents[1] / '.env')
from .risk_engine import analyze_risks, simulate_scenario, DEMO_SCENARIOS
from .agronomy_v4 import build_agronomy
from .five_day import build_five_day_forecast
from .crop_risk import (router as crop_risk_router, evaluate_crop_risk,
                        crop_by_id, crop_stages, resolve_crop_id)

from .auth import router as auth_router, auth_guard
from .monitoring import router as monitoring_router, capture_dashboard, record_event
from .backups import router as backup_router, preserve_previous
from .compression import ReadGZipMiddleware
from .reports import report_router
from .workspace_layouts import router as workspace_router
from .onboarding import router as onboarding_router
from . import field_store, inspections, farm

app = FastAPI(title='AgroRadar AI API', version='5.0.0')
# Register inside auth_guard: its streaming response wrapper otherwise hides
# the final body size, so even tiny health and status responses get compressed.
app.add_middleware(ReadGZipMiddleware, minimum_size=1024, compresslevel=4)
app.middleware('http')(auth_guard)
app.include_router(auth_router)
app.include_router(workspace_router)
app.include_router(onboarding_router)
app.include_router(monitoring_router)
app.include_router(crop_risk_router)
app.include_router(backup_router)
app.include_router(field_store.router)
app.include_router(inspections.router)
app.include_router(farm.router)

@app.get('/api/public-config', include_in_schema=False)
def public_client_config():
    """Only the Yandex Maps browser key; never DeepSeek or OpenWeather secrets."""
    return {'yandex_maps_api_key': os.getenv('VITE_YANDEX_MAPS_API_KEY', '').strip()}

logger = logging.getLogger(__name__)
app.add_middleware(
    CORSMiddleware,
    allow_origins=['http://localhost:5173', 'http://127.0.0.1:5173'],
    allow_methods=['GET', 'POST', 'PUT', 'DELETE'], allow_headers=['*'],
)

# Fictional fields; coordinates are illustrative and not a record of actual farms.
FIELDS = [
    {'id': 1, 'name': 'Поле Северное', 'crop': 'Пшеница', 'area_ha': 124, 'lat': 50.612, 'lon': 36.578},
    {'id': 2, 'name': 'Поле Восточное', 'crop': 'Подсолнечник', 'area_ha': 87, 'lat': 50.635, 'lon': 36.653},
    {'id': 3, 'name': 'Поле Южное', 'crop': 'Кукуруза', 'area_ha': 156, 'lat': 50.563, 'lon': 36.613},
    {'id': 4, 'name': 'Поле Западное', 'crop': 'Соя', 'area_ha': 93, 'lat': 50.592, 'lon': 36.505},
]

# Read-only legacy inputs and optional compatibility export on new installations.
DATA_DIR = Path(os.getenv('AGRORADAR_DATA_DIR', str(Path(__file__).resolve().parents[1] / 'data')))
GEOMETRY_FILE = DATA_DIR / 'field_geometries.json'
CATALOG_FILE = DATA_DIR / 'fields.json'
CATALOG_LOCK = threading.RLock()

class GeometryUpdate(BaseModel):
    coordinates: list[list[float]]


class FieldMetadata(BaseModel):
    name: str
    crop: str
    description: str = ''
    # Optional for compatibility with older frontend versions.
    sowing_date: str | None = None
    growth_stage: str | None = None
    soil_type: str | None = None
    crop_id: str | None = None
    crop_stage_code: str | None = None
    farm: str | None = None
    irrigated: bool | None = None
    notes: str | None = None


class FieldObservationCreate(BaseModel):
    text: str
    observed_on: str | None = None
    season_id: int | None = None


class FieldCreate(FieldMetadata):
    # GeoJSON coordinate order: longitude, latitude.
    coordinates: list[list[float]]


def normalise_metadata(payload: FieldMetadata) -> dict:
    name = payload.name.strip()
    crop = payload.crop.strip()
    description = payload.description.strip()
    if not 1 <= len(name) <= 100:
        raise HTTPException(422, 'Название поля должно содержать от 1 до 100 символов')
    if not 1 <= len(crop) <= 80:
        raise HTTPException(422, 'Укажи культуру (до 80 символов)')
    if len(description) > 2000:
        raise HTTPException(422, 'Описание не должно превышать 2000 символов')
    data = {'name': name, 'crop': crop, 'description': description}
    for key, maximum in (('farm', 120), ('notes', 2000)):
        if key in payload.model_fields_set:
            value = (getattr(payload, key) or '').strip()
            if len(value) > maximum:
                raise HTTPException(422, f'Превышено ограничение в {maximum} символов.')
            data[key] = value
    if 'irrigated' in payload.model_fields_set:
        data['irrigated'] = payload.irrigated
    return data


def validate_iso_date(value: str | None, title: str) -> str:
    if value is None or not value.strip():
        return ''
    value = value.strip()
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(422, f'{title}: дата должна быть в формате ГГГГ-ММ-ДД') from exc
    if parsed.isoformat() != value:
        raise HTTPException(422, f'{title}: дата должна быть в формате ГГГГ-ММ-ДД')
    return value


def normalise_agronomy(payload: FieldMetadata) -> dict:
    # Only supplied values are updated so old clients won't erase profile data.
    result = {}
    for key, title, max_length in (
        ('growth_stage', 'Фаза развития', 100),
        ('soil_type', 'Тип почвы', 100),
    ):
        supplied = getattr(payload, key)
        if supplied is not None:
            value = supplied.strip()
            if len(value) > max_length:
                raise HTTPException(422, f'{title}: не более {max_length} символов')
            result[key] = value
    if payload.sowing_date is not None:
        result['sowing_date'] = validate_iso_date(payload.sowing_date, 'Дата посева')
    if payload.crop_id is not None:
        cid = payload.crop_id.strip()
        if cid and not crop_by_id(cid):
            raise HTTPException(422, 'Культура отсутствует в научном справочнике.')
        if cid and payload.crop.strip().casefold().replace('ё','е') != crop_by_id(cid)['name_ru'].casefold().replace('ё','е'):
            raise HTTPException(422, 'Название культуры и выбранный crop_id не совпадают.')
        result['crop_id'] = cid
    if payload.crop_stage_code is not None:
        stage = payload.crop_stage_code.strip()
        cid = payload.crop_id or ''
        if stage and (not cid or stage not in {x['code'] for x in crop_stages(cid)}):
            raise HTTPException(422, 'Стадия не поддерживается для выбранной культуры.')
        result['crop_stage_code'] = stage
    return result


def new_observation(payload: FieldObservationCreate) -> dict:
    content = payload.text.strip()
    if not 1 <= len(content) <= 1000:
        raise HTTPException(422, 'Наблюдение: от 1 до 1000 символов')
    observed_on = validate_iso_date(payload.observed_on, 'Дата наблюдения') or date.today().isoformat()
    return {
        'id': uuid.uuid4().hex,
        'observed_on': observed_on,
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'text': content,
        'source': 'manual',
    }


def legacy_catalog() -> dict:
    # Only for the initial migration. Even an empty v4 catalog is authoritative.
    if not CATALOG_FILE.exists():
        return {'version': 1, 'next_id': 5,
                'fields': [{**field, 'description': '', 'kind': 'demo',
                            'sowing_date': '', 'growth_stage': '', 'soil_type': '',
                            'observations': []} for field in FIELDS]}
    try:
        catalog = json.loads(CATALOG_FILE.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, OSError) as exc:
        raise HTTPException(500, 'Каталог полей повреждён. Восстанови fields.json из резервной копии.') from exc
    if (not isinstance(catalog, dict) or not isinstance(catalog.get('fields'), list)
            or type(catalog.get('next_id')) is not int):
        raise HTTPException(500, 'Неверный формат каталога fields.json')
    return catalog


def save_catalog(catalog: dict) -> None:
    CATALOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    preserve_previous(CATALOG_FILE)
    temporary = CATALOG_FILE.with_name(CATALOG_FILE.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(CATALOG_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def legacy_geometries() -> dict:
    if not GEOMETRY_FILE.exists():
        return {}
    try:
        data = json.loads(GEOMETRY_FILE.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, OSError) as exc:
        raise HTTPException(500, 'Файл сохранённых границ повреждён или недоступен') from exc
    if not isinstance(data, dict):
        raise HTTPException(500, 'Неверный формат данных геометрии')
    return data


def polygon_area_center(ring: list[list[float]]) -> tuple[float, float, float]:
    """Approximate small parcel area and centroid in a local equirectangular projection."""
    avg_lat = sum(point[1] for point in ring[:-1]) / (len(ring)-1)
    cos_lat = math.cos(math.radians(avg_lat))
    xy = [(math.radians(lon) * 6371008.8 * cos_lat,
           math.radians(lat) * 6371008.8) for lon, lat in ring]
    doubled = 0.0
    center_x, center_y = 0.0, 0.0
    for (x1, y1), (x2, y2) in zip(xy, xy[1:]):
        cross = x1*y2 - x2*y1
        doubled += cross
        center_x += (x1+x2)*cross
        center_y += (y1+y2)*cross
    if abs(doubled) < 1:
        raise HTTPException(422, 'Площадь контура слишком мала')
    center_lon = math.degrees((center_x / (3*doubled)) / (6371008.8*cos_lat))
    center_lat = math.degrees((center_y / (3*doubled)) / 6371008.8)
    return abs(doubled)/2/10000, center_lat, center_lon


def _segments_intersect(a, b, c, d) -> bool:
    """Reject crossings, endpoint touches and collinear overlaps.

    The old strict orientation test missed touching/overlapping edges. Such
    rings may render differently on maps and produce misleading hectare data.
    """
    epsilon = 1e-14

    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def sign(value):
        return 1 if value > epsilon else -1 if value < -epsilon else 0

    def on_segment(p, q, r):
        return (min(p[0], r[0]) - 1e-10 <= q[0] <= max(p[0], r[0]) + 1e-10
                and min(p[1], r[1]) - 1e-10 <= q[1] <= max(p[1], r[1]) + 1e-10)

    o1, o2, o3, o4 = (cross(a, b, c), cross(a, b, d),
                       cross(c, d, a), cross(c, d, b))
    if sign(o1) * sign(o2) < 0 and sign(o3) * sign(o4) < 0:
        return True
    return (sign(o1) == 0 and on_segment(a, c, b)
            or sign(o2) == 0 and on_segment(a, d, b)
            or sign(o3) == 0 and on_segment(c, a, d)
            or sign(o4) == 0 and on_segment(c, b, d))


def validate_ring(coords: list[list[float]]) -> list[list[float]]:
    if not 3 <= len(coords) <= 501:
        raise HTTPException(422, 'Нужно от 3 до 500 вершин')
    ring = []
    for point in coords:
        if len(point) != 2 or not all(math.isfinite(value) for value in point):
            raise HTTPException(422, 'Каждая вершина должна иметь конечные lon и lat')
        lon, lat = point
        if not -180 <= lon <= 180 or not -85 <= lat <= 85:
            raise HTTPException(422, 'Координаты вне допустимых пределов')
        if not ring or ring[-1] != [lon, lat]:
            ring.append([lon, lat])
    if ring[0] == ring[-1]:
        ring.pop()
    if len(ring) < 3:
        raise HTTPException(422, 'Необходимо хотя бы три разные вершины')
    if len({tuple(vertex) for vertex in ring}) != len(ring):
        raise HTTPException(422, 'Контур не может повторно проходить через вершину')
    # Consecutive collinear segments may be extended, but must not backtrack
    # over the same edge (which would create overlapping geometry).
    for i, current in enumerate(ring):
        prev, following = ring[i - 1], ring[(i + 1) % len(ring)]
        incoming = (prev[0] - current[0], prev[1] - current[1])
        outgoing = (following[0] - current[0], following[1] - current[1])
        cross = incoming[0] * outgoing[1] - incoming[1] * outgoing[0]
        dot = incoming[0] * outgoing[0] + incoming[1] * outgoing[1]
        if abs(cross) < 1e-14 and dot > 0:
            raise HTTPException(422, 'Контур не может накладывать соседние стороны')
    ring.append(ring[0][:])
    edge_count = len(ring)-1
    for i in range(edge_count):
        for j in range(i+1, edge_count):
            if j == i+1 or (i==0 and j==edge_count-1):
                continue
            if _segments_intersect(ring[i], ring[i+1], ring[j], ring[j+1]):
                raise HTTPException(422, 'Контур пересекает сам себя')
    area, _, _ = polygon_area_center(ring)
    if area > 100000:
        raise HTTPException(422, 'Контур слишком большой: проверьте координаты')
    return ring


def effective_fields() -> list[dict]:
    return field_store.read_fields()


DEMO_WEATHER = {
    1: {'temperature_c': -2.0, 'humidity_pct': 83, 'wind_ms': 3.1},
    2: {'temperature_c': 2.1, 'humidity_pct': 71, 'wind_ms': 4.0},
    3: {'temperature_c': 8.4, 'humidity_pct': 58, 'wind_ms': 2.4},
    4: {'temperature_c': 5.3, 'humidity_pct': 66, 'wind_ms': 5.0},
}
# Demo minimum over next 24 h, deliberately independent from the observed temperature.
DEMO_FORECAST_MINIMUM = {1: -3.6, 2: 1.4, 3: 4.8, 4: 2.6}
_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 900  # 15 minutes; in production use Redis/shared caching.


def find_field(field_id: int) -> dict:
    records = field_store.read_fields(field_id)
    if not records:
        raise HTTPException(status_code=404, detail='Поле не найдено')
    return records[0]


def _approx_demo_ring(field: dict, variation: int) -> list[list[float]]:
    """Illustrative polygons anchored in WGS84 (lon,lat), not real field borders.

    Dimensions use reported hectares to set a plausible bounding rectangle.
    These geometries must never be interpreted as surveyed boundaries.
    """
    area_sq_m = field['area_ha'] * 10_000
    ratio = [1.5, 1.1, 1.7, 1.25][variation]
    width_m, height_m = math.sqrt(area_sq_m * ratio), math.sqrt(area_sq_m / ratio)
    lon_m = 111_320 * math.cos(math.radians(field['lat']))
    lat_m = 111_320
    dx, dy = width_m / (2 * lon_m), height_m / (2 * lat_m)
    cx, cy = field['lon'], field['lat']
    return [[round(cx-dx, 7), round(cy-dy, 7)],
            [round(cx+dx, 7), round(cy-dy, 7)],
            [round(cx+dx, 7), round(cy+dy, 7)],
            [round(cx-dx, 7), round(cy+dy, 7)],
            [round(cx-dx, 7), round(cy-dy, 7)]]


def make_feature(field: dict, index: int, stored: dict) -> dict:
    own = stored.get(str(field['id']))
    ring = own['coordinates'] if own else _approx_demo_ring(field, index % 4)
    return {'type': 'Feature', 'id': field['id'], 'properties': {
        'field_id': field['id'], 'name': field['name'], 'crop': field['crop'],
        'description': field.get('description', ''), 'kind': field.get('kind', 'demo'),
        'sowing_date': field.get('sowing_date', ''),
        'growth_stage': field.get('growth_stage', ''),
        'soil_type': field.get('soil_type', ''),
        'area_ha': field['area_ha'], 'geometry_source': 'user_drawn' if own else 'demo_generated',
        'geometry_accuracy': 'user_traced_not_surveyed' if own else 'illustrative_not_surveyed',
    }, 'geometry': {'type': 'Polygon', 'coordinates': [ring]}}


def risk_from_temperature(min_temp_c: float, basis: str) -> dict:
    # Screening temperature thresholds, not validated crop damage or frost probability.
    if min_temp_c <= 0:
        level, label, reason = ('high', 'Высокий', 'Ожидается температура 0 °C или ниже: проверьте риск заморозка.')
    elif min_temp_c <= 3:
        level, label, reason = ('medium', 'Умеренный', 'Ожидается +0…+3 °C: рекомендуется наблюдение за прогнозом.')
    else:
        level, label, reason = ('low', 'Низкий', 'По температурному порогу заморозок не выявлен.')
    return {'level': level, 'label': label, 'reason': reason, 'basis': basis,
            'min_temperature_next_24h_c': min_temp_c,
            'rule': '<=0 °C: высокий; (0,3] °C: умеренный; >3 °C: низкий'}


def _demo_data(field: dict) -> dict:
    # Synthetic time-series is visibly tagged DEMO throughout the UI; it is not a weather prediction.
    sample = DEMO_WEATHER.get(field['id'], {'temperature_c': 8.0, 'humidity_pct': 65, 'wind_ms': 3.0})
    current = sample['temperature_c']
    minimum = DEMO_FORECAST_MINIMUM.get(field['id'], 4.2)
    offsets = [0, .2, .5, .85, 1, .65, .38, .14]
    now = int(datetime.now(timezone.utc).timestamp())
    start = (now // 10800 + 1) * 10800  # align 3-hourly example timestamps
    points = [{'timestamp': start + index * 10800,
               'temperature_c': round(current + (minimum - current) * factor, 1),
               'precipitation_probability_pct': None,
               'rain_mm_3h': None, 'humidity_pct': None, 'wind_ms': None, 'wind_gust_ms': None}
              for index, factor in enumerate(offsets)]
    # All five days are explicitly synthetic when no OpenWeather key is set.
    extended = points + [
        {**points[index % 8],
         'timestamp': start + index * 10800,
         'temperature_c': round(points[index % 8]['temperature_c'] + ((index // 8) % 3 - 1) * 1.2, 1)}
        for index in range(8, 40)
    ]
    return {'forecast_state': 'demo', 'forecast_updated_at': None,
            'weather': {**sample, 'source': 'demo', 'observed_at': None},
            'forecast': {'min_temperature_next_24h_c': minimum,
                         'source': 'demo', 'sample_count': len(points),
                         'period_hours': 24, 'points': points},
            'five_day_forecast': build_five_day_forecast(extended, 'demo', field, issued_at=now)}


# One ASGI event loop in the local launcher. Join identical outstanding requests
# instead of queuing multiple copies of the same network call.
from functools import lru_cache

from . import weather_store

_INFLIGHT: dict[tuple, asyncio.Task] = {}


@lru_cache(maxsize=1)
def _weather_slots(loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
    # asyncio primitives bind to an event loop; do not reuse across restarts.
    return asyncio.Semaphore(4)


def _provider_key(endpoint: str, field: dict, key: str) -> tuple:
    fingerprint = hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]
    return (endpoint, field['lat'], field['lon'], fingerprint)


async def _openweather_request(endpoint: str, field: dict, key: str) -> dict:
    cache_key = _provider_key(endpoint, field, key)
    cached = _CACHE.get(cache_key)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    loop_key = (asyncio.get_running_loop(), cache_key)
    task = _INFLIGHT.get(loop_key)
    if task is None:
        task = asyncio.create_task(_fetch_provider(endpoint, field, key, cache_key))
        _INFLIGHT[loop_key] = task
        task.add_done_callback(lambda _: _INFLIGHT.pop(loop_key, None))
    # One disconnect must not cancel another client's pending request.
    return await asyncio.shield(task)


async def _fetch_provider(endpoint: str, field: dict, key: str, cache_key: tuple) -> dict:
    async with _weather_slots(asyncio.get_running_loop()):
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=10.0)) as client:
            for attempt in range(2):
                try:
                    await asyncio.to_thread(weather_store.reserve_request)
                    response = await client.get(
                        'https://api.openweathermap.org/data/2.5/' + endpoint,
                        params={'lat': field['lat'], 'lon': field['lon'],
                                'appid': key, 'units': 'metric', 'lang': 'ru'},
                    )
                    response.raise_for_status()
                    data = response.json()
                    if not isinstance(data, dict):
                        raise ValueError('OpenWeather returned non-object JSON')
                    data['_received_at'] = datetime.now(timezone.utc).isoformat(timespec='microseconds')
                    ttl = min(_CACHE_TTL_SECONDS, weather_store.stale_minutes() * 60)
                    _CACHE[cache_key] = (time.monotonic() + ttl, data)
                    return data
                except httpx.HTTPStatusError as exc:
                    # Retry only transient provider errors; never retry 401/bad key.
                    if attempt == 0 and exc.response.status_code in (429, 500, 502, 503, 504):
                        await asyncio.sleep(0.7)
                        continue
                    raise
                except (httpx.TimeoutException, httpx.TransportError):
                    if attempt == 0:
                        await asyncio.sleep(0.7)
                        continue
                    raise
    raise RuntimeError('Unexpected OpenWeather retry state')


async def field_conditions(field: dict) -> dict:
    key = os.getenv('OPENWEATHER_API_KEY', '').strip()
    if not key:
        return _demo_data(field)
    try:
        current, future = await asyncio.gather(
            _openweather_request('weather', field, key),
            _openweather_request('forecast', field, key),
            return_exceptions=True,
        )
        for response in (current, future):
            if isinstance(response, BaseException):
                raise response
        received = future.get('_received_at') or datetime.now(timezone.utc).isoformat(timespec='microseconds')
        now = datetime.fromisoformat(received).timestamp()
        all_timestamps = [entry for entry in future['list']
                          if now <= float(entry['dt']) < now + 5 * 24 * 3600]
        timestamps = [entry for entry in all_timestamps if float(entry['dt']) <= now + 24 * 3600]
        # Values are from three-hour forecast intervals; they are NOT field observations.
        if not timestamps:
            raise ValueError('В прогнозе нет точек на ближайшие 24 часа')
        all_timestamps.sort(key=lambda entry: entry['dt'])
        minimum = round(min(float(entry['main']['temp_min']) for entry in timestamps), 1)
        all_points = []
        for entry in all_timestamps:
            probability = entry.get('pop')
            rain = entry.get('rain') or {}
            all_points.append({
                'timestamp': int(entry['dt']),
                'temperature_c': round(float(entry['main']['temp']), 1),
                'minimum_temperature_c': round(float(entry['main']['temp_min']), 1),
                'precipitation_probability_pct': (
                    round(max(0, min(1, float(probability))) * 100)
                    if probability is not None else None
                ),
                'rain_mm_3h': round(float(rain.get('3h', 0)), 2),
                'humidity_pct': (int(entry['main']['humidity']) if 'humidity' in entry.get('main', {}) else None),
                'wind_ms': (round(float(entry['wind']['speed']), 1) if 'speed' in entry.get('wind', {}) else None),
                'wind_gust_ms': (round(float(entry['wind']['gust']), 1) if 'gust' in entry.get('wind', {}) else None),
            })
        points = [p for p in all_points if p['timestamp'] <= now + 24 * 3600]
        conditions = {
            'forecast_state': 'fresh', 'forecast_updated_at': received,
            'weather': {
                'temperature_c': round(float(current['main']['temp']), 1),
                'humidity_pct': int(current['main']['humidity']),
                'wind_ms': round(float(current.get('wind', {}).get('speed', 0)), 1),
                'source': 'openweather_current',
                'observed_at': datetime.fromtimestamp(int(current['dt']), timezone.utc).isoformat(),
            },
            'forecast': {'min_temperature_next_24h_c': minimum,
                         'source': 'openweather_forecast_3h',
                         'sample_count': len(timestamps), 'period_hours': 24,
                         'points': points},
            'five_day_forecast': build_five_day_forecast(
                all_points, 'openweather_forecast_3h', field, issued_at=int(now)),
        }
        # Reject malformed non-finite provider values before SQLite or JSON output.
        json.dumps(conditions, allow_nan=False)
        return conditions
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        reason = ('OpenWeather отклонил API-ключ (HTTP 401).' if code == 401 else
                  'OpenWeather ограничил частоту запросов (HTTP 429).' if code == 429 else
                  f'OpenWeather вернул HTTP {code}.')
        raise HTTPException(status_code=503, detail=(
            f'{reason} Поле «{field.get("name", field.get("id", "?"))}». '
            'Ключ менять не нужно, если отдельная проверка weather/forecast возвращает 200.'
        )) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=503, detail=(
            f'OpenWeather не ответил вовремя для поля «{field.get("name", "?")}». '
            'Повтори запрос немного позже: API-ключ может быть исправен.'
        )) from exc
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail=(
            f'Ошибка соединения с OpenWeather для поля «{field.get("name", "?")}»: '
            f'{type(exc).__name__}. Проверь доступность сервиса или повтори запрос.'
        )) from exc
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError, AttributeError) as exc:
        raise HTTPException(status_code=503, detail=(
            f'Не удалось разобрать погодные данные поля «{field.get("name", "?")}»: '
            f'{type(exc).__name__}. Ключ может быть действительным; требуется проверить ответ API.'
        )) from exc



async def compose_field(field: dict) -> dict:
    # Active acquisition for explicit single-field queries, AI and the scheduler.
    try:
        conditions = await field_conditions(field)
    except HTTPException as exc:
        if exc.status_code == 503:
            try:
                await asyncio.to_thread(weather_store.record_failure, field, str(exc.detail))
            except (sqlite3.Error, OSError):
                logger.warning("Cannot record provider failure for field %s", field["id"])
        raise
    result = analyze_field(field, conditions)
    if result.get('forecast_state') == 'fresh':
        try:
            await asyncio.to_thread(capture_dashboard, [result])
        except (sqlite3.Error, OSError) as exc:
            logger.warning('Forecast persistence unavailable: %s', type(exc).__name__)
            raise HTTPException(503, 'Получен прогноз, но не удалось записать его в архив.') from exc
    return result


def analyze_field(field: dict, conditions: dict) -> dict:
    forecast = conditions['forecast']
    temperature_risk = risk_from_temperature(forecast['min_temperature_next_24h_c'],
                                          'forecast_24h' if forecast['source'] != 'demo' else 'demo_forecast_24h')
    analysis = analyze_risks(conditions['weather'], forecast, field)
    crop_analysis = evaluate_crop_risk(field, forecast)
    return {**field, **conditions,
            'crop_risk_analysis': crop_analysis,
            'risk': analysis['overall'],  # backward-compatible color/level used by map
            'temperature_risk': temperature_risk,
            'risk_analysis': analysis}


def unavailable_field(field: dict, detail: str) -> dict:
    """Preserve field metadata while marking failed weather as genuinely unknown.

    No synthetic numbers are substituted for a failed provider request.
    This is a degraded response, NOT a claim that conditions are safe.
    """
    weather = {
        'temperature_c': None, 'humidity_pct': None, 'wind_ms': None,
        'source': 'unavailable', 'observed_at': None,
    }
    forecast = {
        'min_temperature_next_24h_c': None, 'source': 'unavailable',
        'sample_count': 0, 'period_hours': 24, 'points': [],
    }
    analysis = analyze_risks(weather, forecast, field)
    explanation = 'Погодные данные временно недоступны. Оценка рисков не выполнена.'
    analysis['overall']['reason'] = explanation
    temperature_risk = {
        'level': 'unknown', 'label': 'Нет данных',
        'reason': explanation, 'basis': 'unavailable',
        'min_temperature_next_24h_c': None, 'rule': 'Оценка не выполнялась',
    }
    return {
        **field, 'weather': weather, 'forecast': forecast,
        'five_day_forecast': build_five_day_forecast([], 'unavailable', field, issued_at=int(time.time())),
        'risk': analysis['overall'], 'temperature_risk': temperature_risk,
        'risk_analysis': analysis,
        'crop_risk_analysis': evaluate_crop_risk(field, forecast),
        'weather_error': detail, 'forecast_state': 'unavailable', 'forecast_updated_at': None,
    }


async def compose_field_resilient(field: dict) -> dict:
    """Only recover expected provider failures; never suppress code defects."""
    try:
        return await compose_field(field)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return unavailable_field(field, str(exc.detail))


@app.get('/api/health')
def health():
    return {'status': 'ok', 'version': '5.0.0',
            'weather_mode': 'live' if os.getenv('OPENWEATHER_API_KEY', '').strip() else 'demo'}


@app.get('/api/fields')
def fields(include_archived: bool = False):
    return field_store.read_fields(include_archived=include_archived)


@app.get('/api/fields.geojson')
def fields_geojson(include_archived: bool = False):
    records = field_store.read_fields(include_archived=include_archived, geometry=True)
    stored = {str(f['id']): {'coordinates': f['coordinates']} for f in records if 'coordinates' in f}
    return {'type': 'FeatureCollection',
            'features': [make_feature(field, index, stored)
                         for index, field in enumerate(records)],
            'metadata': {'crs': 'EPSG:4326',
                         'notice': 'Демо-границы приблизительны. Нарисованные контуры — пользовательские, не кадастровые.'}}


@app.get('/api/fields/{field_id}')
def field_detail(field_id: int):
    return find_field(field_id)


@app.post('/api/fields/{field_id}/refresh')
async def refresh_field(field_id: int, request: Request):
    if request.state.agro_user.get('role') != 'admin':
        raise HTTPException(403, 'Обновление доступно только администратору.')
    field = find_field(field_id)
    key = os.getenv('OPENWEATHER_API_KEY', '').strip()
    if not key:
        raise HTTPException(409, 'Обновление невозможно без ключа OpenWeather.')
    # An explicit refresh bypasses the 15-minute response cache, never the budget.
    for endpoint in ('weather', 'forecast'):
        _CACHE.pop(_provider_key(endpoint, field, key), None)
    details = await compose_field(field)
    await asyncio.to_thread(record_event, request.state.agro_user['username'], 'forecast_refreshed', field_id)
    return details


@app.get('/api/fields/{field_id}/weather')
async def field_weather(field_id: int):
    return (await compose_field(find_field(field_id)))['weather']


@app.get('/api/fields/{field_id}/forecast')
async def field_forecast(field_id: int):
    return (await compose_field(find_field(field_id)))['forecast']


@app.get('/api/fields/{field_id}/five-day-forecast')
async def field_five_day_forecast(field_id: int):
    details = await compose_field_resilient(find_field(field_id))
    return details['five_day_forecast']


@app.get('/api/fields/{field_id}/risks')
async def field_risks(field_id: int):
    details = await compose_field_resilient(find_field(field_id))
    return {'field_id': field_id, 'risk_type': 'multi_weather_screening_24h',
            'forecast_state': details['forecast_state'], 'forecast_updated_at': details['forecast_updated_at'],
            'risk': details['risk'], 'temperature_risk': details['temperature_risk'],
            'risk_analysis': details['risk_analysis'],
            'crop_risk_analysis': details['crop_risk_analysis'],
            'weather': details['weather'], 'forecast': details['forecast'],
            'disclaimer': details['risk_analysis']['disclaimer']}


@app.get('/api/fields/{field_id}/agronomy')
async def field_agronomy(field_id: int):
    """V4 detail: scientific references and optional 7-day water context.

    Only on explicit selected-field request. Never fetches additional
    providers for all 500 fields on the main dashboard.
    """
    field = find_field(field_id)
    details = (await asyncio.to_thread(weather_overview, [field]))[0]
    return await build_agronomy(field, details["forecast"])


@app.get('/api/risks/scenarios')
def list_risk_scenarios():
    return {'scenarios': [{'id': key, **detail} for key, detail in DEMO_SCENARIOS.items()],
            'notice': 'Только синтетические сценарии; реальную погоду и поля не меняют.'}


@app.get('/api/risks/scenarios/{scenario}')
def risk_scenario(scenario: str):
    if scenario not in DEMO_SCENARIOS:
        raise HTTPException(404, 'Такого демонстрационного сценария нет')
    return simulate_scenario(scenario)


def weather_overview(fields: list[dict]) -> list[dict]:
    """Read-only display path shared by dashboard, reports and farm statistics."""
    if not os.getenv('OPENWEATHER_API_KEY', '').strip():
        return [analyze_field(field, _demo_data(field)) for field in fields]
    samples = weather_store.latest_samples([field['id'] for field in fields])
    results = []
    for field in fields:
        try:
            conditions = weather_store.cached_conditions(field, samples.get(field['id']))
            if conditions['forecast_state'] == 'fresh':
                results.append(analyze_field(field, conditions))
            else:
                results.append({**unavailable_field(field, conditions['weather_error']), **conditions})
        except (ValueError, TypeError, KeyError, IndexError, OverflowError) as exc:
            logger.warning("Cannot read weather snapshot for field %s: %s", field['id'], type(exc).__name__)
            results.append(unavailable_field(field, 'Повреждён снимок прогноза. Обновите поле.'))
    return results


@app.get('/api/dashboard')
def dashboard():
    results = weather_overview(effective_fields())
    degraded = [field for field in results if field['weather']['source'] == 'unavailable']
    if not os.getenv('OPENWEATHER_API_KEY', '').strip():
        # Keep the existing, explicitly synthetic training history.
        try:
            capture_dashboard(results)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Risk-history persistence unavailable: %s", type(exc).__name__)
    return {
        'fields': results, 'count': len(results),
        'high_risk_count': sum(field['risk']['level'] == 'high' for field in results),
        'degraded_count': len(degraded),
        'degraded_field_ids': [field['id'] for field in degraded],
        'mode': 'demo' if not os.getenv('OPENWEATHER_API_KEY', '').strip() else 'live_forecast',
    }


@app.post('/api/fields', status_code=status.HTTP_201_CREATED)
def create_field(payload: FieldCreate, request: Request):
    meta = normalise_metadata(payload)
    ring = validate_ring(payload.coordinates)
    area, lat, lon = polygon_area_center(ring)
    with field_store.write() as conn:
        field_id = conn.execute('SELECT next_id FROM field_schema').fetchone()[0]
        field_store.unique_name(conn, meta['name'], field_id)
        conn.execute('UPDATE field_schema SET next_id=next_id+1')
        field_store.insert_field(conn, {
            'id': field_id, **meta, **normalise_agronomy(payload),
            'registered_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'kind': 'user', 'area_ha': round(area, 2), 'lat': round(lat, 6),
            'lon': round(lon, 6), 'coordinates': ring,
        })
        field_store.audit(conn, request, 'field_created', field_id, meta['name'])
        field = field_store.rows(conn, field_id)[0]
    _CACHE.clear()
    return {'created': True, 'field': field}


@app.put('/api/fields/{field_id}')
def edit_field(field_id: int, payload: FieldMetadata, request: Request):
    meta = {**normalise_metadata(payload), **normalise_agronomy(payload)}
    with field_store.write() as conn:
        target = field_store.require_field(conn, field_id)
        meta['name_key'] = field_store.unique_name(conn, meta['name'], field_id)
        if 'description' not in payload.model_fields_set:
            meta.pop('description')
        if target['crop'] != meta['crop']:
            meta.setdefault('crop_id', '')
            meta.setdefault('crop_stage_code', '')
        season = field_store.active_season(conn, field_id)
        if season is not None:
            changed = {key: meta[key] for key in ('crop', 'sowing_date', 'growth_stage') if key in meta}
            field_store.validate_season_dates({**season, **changed})
            field_store.update(conn, 'field_seasons', season['id'], changed)
        field_store.update(conn, 'fields', field_id, meta)
        field_store.audit(conn, request, 'field_updated', field_id, meta['name'])
        field = field_store.rows(conn, field_id)[0]
    return {'saved': True, 'field': field}


@app.get('/api/fields/{field_id}/observations')
def field_observations(field_id: int):
    field = find_field(field_id)
    return {'field_id': field_id, 'observations': field.get('observations', [])}


@app.post('/api/fields/{field_id}/observations', status_code=status.HTTP_201_CREATED)
def create_field_observation(field_id: int, payload: FieldObservationCreate, request: Request):
    observation = new_observation(payload)
    with field_store.write() as conn:
        field_store.require_field(conn, field_id)
        count = conn.execute('SELECT COUNT(*) FROM field_observations WHERE field_id=?', (field_id,)).fetchone()[0]
        if count >= 500:
            raise HTTPException(422, 'Достигнут предел 500 наблюдений для одного поля')
        season_id = payload.season_id
        if season_id is not None:
            field_store.require_season(conn, field_id, season_id)
        elif not payload.observed_on and (active := field_store.active_season(conn, field_id)):
            season_id = active['id']
        observation['author'] = request.state.agro_user['username']
        observation['season_id'] = season_id
        field_store.insert_note(conn, field_id, observation, season_id)
        field_store.audit(conn, request, 'observation_added', field_id)
    return {'created': True, 'field_id': field_id, 'observation': observation}


@app.delete('/api/fields/{field_id}/observations/{observation_id}')
def delete_field_observation(field_id: int, observation_id: str, request: Request):
    with field_store.write() as conn:
        field_store.require_field(conn, field_id)
        deleted = conn.execute('DELETE FROM field_observations WHERE field_id=? AND id=?',
                               (field_id, observation_id))
        if not deleted.rowcount:
            raise HTTPException(404, 'Наблюдение не найдено')
        field_store.audit(conn, request, 'observation_deleted', field_id)
    return {'deleted': True, 'observation_id': observation_id}


@app.delete('/api/fields/{field_id}')
def delete_field(field_id: int, request: Request):
    # v4 clients remove a field from the map. Retain all history for recovery.
    field_store.archive(field_id, field_store.Archive(archived=True), request)
    return {'deleted': True, 'archived': True, 'field_id': field_id}


@app.put('/api/fields/{field_id}/geometry')
def update_field_geometry(field_id: int, payload: GeometryUpdate, request: Request):
    ring = validate_ring(payload.coordinates)
    area, lat, lon = polygon_area_center(ring)
    with field_store.write() as conn:
        field_store.require_field(conn, field_id)
        field_store.set_geometry(conn, field_id, ring)
        field_store.update(conn, 'fields', field_id, {
            'area_ha': round(area, 2), 'lat': round(lat, 6), 'lon': round(lon, 6),
        })
        field_store.audit(conn, request, 'geometry_updated', field_id)
        field = field_store.rows(conn, field_id)[0]
    _CACHE.clear()
    return {'saved': True, 'field_id': field_id,
            'feature': make_feature(field, 0, {str(field_id): {'coordinates': ring}})}


@app.delete('/api/fields/{field_id}/geometry')
def reset_field_geometry(field_id: int, request: Request):
    with field_store.write() as conn:
        target = field_store.require_field(conn, field_id)
        original = next((f for f in FIELDS if f['id'] == field_id), None)
        if target['kind'] != 'demo' or not original:
            raise HTTPException(409, 'У созданного поля нет демонстрационной границы. Используй «Изменить контур».')
        conn.execute('DELETE FROM field_geometries WHERE field_id=?', (field_id,))
        field_store.update(conn, 'fields', field_id, {k: original[k] for k in ('lat', 'lon', 'area_ha')})
        field_store.audit(conn, request, 'geometry_reset', field_id)
    _CACHE.clear()
    return {'restored_demo_geometry': True, 'field_id': field_id}


# Printable reports operate on the same already validated field data.
app.include_router(report_router(find_field, weather_overview, effective_fields))

# Inspection tasks belong to existing fields and keep their own audit trail.
from .operations_tasks import build_tasks_router
app.include_router(build_tasks_router(find_field))

# Isolated DeepSeek integration; existing maps, fields and weather endpoints unchanged.
from .ai_assistant import build_ai_router
app.include_router(build_ai_router(find_field, compose_field_resilient))

# Bounded background scanning is OFF by default: enable explicitly for real operations.
from .monitor_scheduler import router as monitor_router, attach_monitor
attach_monitor(app, effective_fields, compose_field_resilient)
app.include_router(monitor_router)

# Separate, opt-in Wi-Fi demo: serve only the compiled React bundle.
# The ordinary START_AGRORADAR.bat launch remains loopback-only.
if os.getenv("AGRORADAR_WIFI_DEMO", "") == "1":
    from .wifi_web import enable_wifi_site
    enable_wifi_site(app)

