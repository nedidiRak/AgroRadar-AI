"""Offline recovery into a NEW directory: python -m app.restore backup.zip new-data."""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from .backups import DB_NAME, LEGACY_NAMES, PHOTO_NAME, UI_DB_NAME, photo_names


def _allowed(name: str) -> bool:
    if name in (DB_NAME, UI_DB_NAME, *LEGACY_NAMES):
        return True
    return name.startswith("photos/") and bool(PHOTO_NAME.fullmatch(name[7:]))


def restore(archive: Path, destination: Path) -> Path:
    """Only restore trusted AgroRadar backups. Never touch an existing instance."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Укажите новый, ещё не созданный каталог.")
    with zipfile.ZipFile(archive) as source:
        manifest = json.loads(source.read("BACKUP_README.json"))
        if not isinstance(manifest, dict) or manifest.get("product") != "AgroRadar AI":
            raise ValueError("Это не резервная копия AgroRadar AI.")
        files = manifest.get("included")
        if not files or not isinstance(files, list) or not all(isinstance(n, str) and _allowed(n) for n in files):
            raise ValueError("Неизвестный состав файлов или пустой архив.")
        expected = {"BACKUP_README.json", *(f"data/{name}" for name in files)}
        if (len(files) + 1 != len(expected) or len(expected) != len(source.namelist())
                or expected != set(source.namelist())):
            raise ValueError("Состав архива не соответствует описанию.")
        destination.parent.mkdir(exist_ok=True, parents=True)
        if sum(item.file_size for item in source.infolist()) > shutil.disk_usage(destination.parent).free:
            raise ValueError("Для восстановления недостаточно места.")
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            staging = Path(tmp) / "data"
            staging.mkdir()
            for name in files:
                target = staging / name
                target.parent.mkdir(exist_ok=True)
                with source.open("data/" + name) as reader, target.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
            photos = {name[7:] for name in files if name.startswith("photos/")}
            linked = set()
            for filename in (DB_NAME, UI_DB_NAME):
                if filename not in files:
                    continue
                with closing(sqlite3.connect(str(staging / filename))) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute(
                            "PRAGMA foreign_key_check").fetchone():
                        raise ValueError("Ошибка проверки целостности SQLite.")
                    if filename == DB_NAME:
                        linked = set(photo_names(db))
            if photos != linked:
                raise ValueError("Фотографии не соответствуют базе данных.")
            if destination.exists() or destination.is_symlink():
                raise FileExistsError("Целевой каталог уже существует.")
            staging.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description="Восстановить доверенную копию в отдельный новый каталог.")
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        path = restore(args.archive, args.destination)
    except (OSError, sqlite3.Error, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    print(f"Данные восстановлены в {path}. Учётные записи и ключи переносятся отдельно.")


if __name__ == "__main__":
    main()
