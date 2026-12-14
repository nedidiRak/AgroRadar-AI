"""Decode field photos from bounded requests, never trust names, MIME or metadata."""
from __future__ import annotations

import hashlib
import io
import os
import re
import struct
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request
from PIL import Image, ImageOps
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from . import monitoring
from .backups import PHOTO_NAME

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 25_000_000
MAX_PHOTOS = 12
CLIENT_ID = r"^[A-Za-z0-9_.-]{8,80}$"
_DECODE_LOCK = threading.Lock()


@dataclass(frozen=True)
class Upload:
    client_id: str
    description: str
    content: bytes

    @property
    def digest(self) -> str:
        # Fixed-size first component separates the two variable-length values.
        return hashlib.sha256(
            hashlib.sha256(self.content).digest() + self.description.encode("utf-8")
        ).hexdigest()


async def read_upload(request: Request) -> Upload:
    """Bound even chunked requests before spooling to disk."""
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "Отправьте фотографию как multipart/form-data.")

    async def limited_stream():
        total = 0
        async for part in request.stream():
            total += len(part)
            if total > MAX_BYTES + 16 * 1024:
                raise HTTPException(413, "Фотография превышает 10 МБ.")
            yield part

    try:
        form = await MultiPartParser(request.headers, limited_stream(), max_files=1,
                                     max_fields=2, max_part_size=4096).parse()
    except (MultiPartException, ValueError, LookupError) as exc:
        raise HTTPException(400, "Не удалось прочитать форму фотографии.") from exc
    try:
        file = form.get("file")
        client_id = form.get("client_id")
        description = form.get("description", "")
        if not isinstance(file, UploadFile):
            raise HTTPException(422, "Выберите фотографию.")
        if not isinstance(client_id, str) or not re.fullmatch(CLIENT_ID, client_id):
            raise HTTPException(422, "Некорректный идентификатор фотографии.")
        if not isinstance(description, str) or len(description) > 500:
            raise HTTPException(422, "Описание фотографии должно содержать до 500 символов.")
        data = await file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "Фотография превышает 10 МБ.")
        return Upload(client_id, description.strip(), data)
    finally:
        await form.close()


def render_jpeg(content: bytes) -> bytes:
    """Serialise decoders to bound peak memory on classroom computers."""
    try:
        with _DECODE_LOCK:
            with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as img:
                if img.width * img.height > MAX_PIXELS:
                    raise HTTPException(413, "Разрешение фотографии превышает 25 Мп.")
                if getattr(img, "is_animated", False):
                    raise HTTPException(415, "Выберите статичную фотографию.")
                img.verify()
            # verify() consumes the stream. Reopen and actually decode the pixels.
            with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as img:
                img.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
                upright = ImageOps.exif_transpose(img)
                # A fresh image cannot inherit GPS, EXIF, comments or embedded profiles.
                clean = Image.new("RGB", upright.size, "white")
                rgba = upright.convert("RGBA")
                clean.paste(rgba, mask=rgba.getchannel("A"))
                output = io.BytesIO()
                clean.save(output, "JPEG", quality=86, optimize=True)
                return output.getvalue()
    except Image.DecompressionBombError as exc:
        raise HTTPException(413, "Разрешение фотографии слишком велико.") from exc
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, TypeError, OverflowError, struct.error) as exc:
        raise HTTPException(415, "Нужна корректная фотография JPEG, PNG или WebP.") from exc


def photo_path(filename: str) -> Path:
    base = monitoring.DATABASE_FILE.parent / "photos"
    if base.is_symlink() or not PHOTO_NAME.fullmatch(filename):
        raise HTTPException(404, "Недопустимый путь фотографии.")
    path = base / filename
    if path.is_symlink():
        raise HTTPException(404, "Фотография недоступна.")
    return path


def write_jpeg(content: bytes) -> Path:
    path = photo_path(uuid.uuid4().hex + ".jpg")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
