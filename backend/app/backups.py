"""Automatic pre-change backups and secure administrator-only data export.

Never includes passwords, API secrets or hashed user credentials in a browser
download. Retains local snapshots of fields and account records for recovery.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import StreamingResponse

DATA_DIR = Path(os.getenv('AGRORADAR_DATA_DIR', str(Path(__file__).resolve().parents[1] / 'data')))
BACKUP_DIR = DATA_DIR / "backups"
MAX_BACKUPS_PER_FILE = 15
router = APIRouter(prefix="/api/admin", tags=["Резервные копии"])


def preserve_previous(path: Path) -> None:
    """Before replacing user-controlled JSON, archive current good bytes."""
    if not path.is_file():
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    archive_name = f"{path.name}.{time.time_ns()}.{uuid.uuid4().hex[:6]}.bak"
    destination = BACKUP_DIR / archive_name
    # O_EXCL prevents accidental overwrites even during rapid consecutive edits.
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as output, path.open("rb") as source:
            shutil.copyfileobj(source, output)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    old = sorted(BACKUP_DIR.glob(f"{path.name}.*.bak"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for obsolete in old[MAX_BACKUPS_PER_FILE:]:
        obsolete.unlink(missing_ok=True)


# Deletions must not remove photos between the SQLite snapshot and ZIP writes.
PHOTO_LOCK = threading.RLock()
PHOTO_NAME = re.compile(r"[a-f0-9]{32}\.jpg")
DB_NAME = "monitoring.sqlite3"
UI_DB_NAME = "ui_layouts.sqlite3"
LEGACY_NAMES = ("fields.json", "field_geometries.json")


def photo_names(db: sqlite3.Connection) -> list[str]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inspection_photos'").fetchone():
        return []
    names = [row[0] for row in db.execute("SELECT filename FROM inspection_photos")]
    if not all(isinstance(name, str) and PHOTO_NAME.fullmatch(name) for name in names):
        raise ValueError("Недопустимый путь к фотографии.")
    return names


def _add_database(bundle, database, name):
    """Snapshot WAL and main file together. Return references from that exact snapshot."""
    if database.is_symlink():
        raise ValueError("Недопустимый путь к базе.")
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / database.name
        with closing(sqlite3.connect(str(database), timeout=10)) as original, \
             closing(sqlite3.connect(str(copy))) as target:
            original.backup(target)
            photos = photo_names(target)
        bundle.write(copy, arcname=f"data/{name}")
    return photos


def _write_archive(output, database: Path, legacy: tuple[Path, Path], *, include_ui=False) -> None:
    included = []
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name, source in zip(LEGACY_NAMES, legacy):
            if source.is_file():
                if source.is_symlink():
                    raise ValueError("JSON-файл не должен быть ссылкой.")
                bundle.write(source, arcname=f"data/{name}")
                included.append(name)
        if database.exists() and database.stat().st_size:
            photos = _add_database(bundle, database, DB_NAME)
            included.append(DB_NAME)
            directory = database.parent / "photos"
            for name in photos:
                item = directory / name
                if directory.is_symlink() or item.is_symlink() or not item.is_file():
                    raise ValueError("Не удалось прочитать все фотографии обследований.")
                bundle.write(item, arcname=f"data/photos/{name}", compress_type=zipfile.ZIP_STORED)
                included.append(f"photos/{name}")
        ui_db = database.parent / UI_DB_NAME
        if include_ui and ui_db.is_file() and ui_db.stat().st_size:
            _add_database(bundle, ui_db, UI_DB_NAME)
            included.append(UI_DB_NAME)
        manifest = {
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "product": "AgroRadar AI", "included": included,
            "excluded_secrets": ["admin_access.txt", "viewer_accounts.json", ".env", ".env.local"],
            "restoration": "From backend: python -m app.restore ARCHIVE.zip NEW_DIRECTORY. Keep credentials separately.",
            "notice": "Содержит координаты, наблюдения и фотографии. Храните в защищённом месте.",
        }
        bundle.writestr("BACKUP_README.json", json.dumps(manifest, ensure_ascii=False, indent=2))


def before_migration(conn: sqlite3.Connection, catalog: Path, geometry: Path):
    """Run before the first schema write, with a SQLite RESERVED lock already held."""
    database = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    if not (catalog.exists() or geometry.exists() or
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone()):
        return
    folder = database.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"before-v5-{time.time_ns()}-{uuid.uuid4().hex[:6]}.zip"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            _write_archive(handle, database, (catalog, geometry))
            handle.flush()
            os.fsync(handle.fileno())
        except Exception:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    temporary.replace(target)


@router.get("/backup")
def download_backup(request: Request):
    """Snapshot only known data and DB-referenced photos. No access credentials."""
    output = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        with PHOTO_LOCK:
            _write_archive(output, DATA_DIR / DB_NAME, tuple(DATA_DIR / name for name in LEGACY_NAMES),
                           include_ui=True)
        output.seek(0)
    except (ValueError, sqlite3.Error, OSError) as exc:
        output.close()
        raise HTTPException(503, "Не удалось создать полную копию. Проверьте базу, свободное место и фотографии.") from exc

    def chunks():
        with output:
            while block := output.read(1024 * 1024):
                yield block

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    return StreamingResponse(
        chunks(), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="AgroRadar-backup-{stamp}.zip"',
                 "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/system")
def system_info(request: Request):
    return {"version": request.app.version,
            "backup_count": sum(1 for path in BACKUP_DIR.glob("*") if path.suffix in {".bak", ".zip"}),
            "history_available": (DATA_DIR / DB_NAME).exists(),
            "field_catalog_exists": (DATA_DIR / DB_NAME).exists() or (DATA_DIR / "fields.json").exists(),
            "note": "API-ключи, пароли и переменные окружения не возвращаются."}
