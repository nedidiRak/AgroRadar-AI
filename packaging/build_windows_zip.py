"""Cross-build the offline Windows x64 package with official embedded CPython.

Run npm ci in frontend, then python packaging/build_windows_zip.py. Pass
--use-dist only after a production build with an empty VITE_YANDEX_MAPS_API_KEY.
Native Windows testing remains a separate step. No production data is read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "AgroRadar-5-Windows-x64"
EMBED = "python-3.12.10-embed-amd64.zip"
EMBED_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
# CPython 3.12 / Windows x64 wheel lock, including Windows-only colorama.
# Uvicorn runs plain asyncio+h11, without Unix event loops or development reload.
WHEELS = {
    "annotated_doc-0.0.7-py3-none-any.whl": "6bc31bbbec6dfaaedc1676dbc11dbda96fe22a2b5c400e9ebad113fec44a9dc6",
    "annotated_types-0.8.0-py3-none-any.whl": "f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0",
    "anyio-4.16.0-py3-none-any.whl": "c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026",
    "certifi-2026.11.20-py3-none-any.whl": "7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f",
    "click-8.5.1-py3-none-any.whl": "8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37",
    "colorama-0.4.6-py2.py3-none-any.whl": "4f1d9991f5acc0ca119f9d443620b77f9d6b33703e51011c16baf57afb285fc6",
    "fastapi-0.165.0-py3-none-any.whl": "896f48462042bb4f162147eb8fac7e858753dc1f486765709baf105d70e4fc5b",
    "h11-0.16.0-py3-none-any.whl": "63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86",
    "httpcore-1.0.9-py3-none-any.whl": "2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55",
    "httpx-0.28.1-py3-none-any.whl": "d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad",
    "idna-3.22-py3-none-any.whl": "31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4",
    "opentelemetry_api-1.46.1-py3-none-any.whl": "d1250d198381c8e55dc42239e073a9c413cd4149281419971ab766f9e8e2e4b5",
    "pillow-13.0.0-cp312-cp312-win_amd64.whl": "ff3fe9eb621fbb9db4c4be33ab946f6bac5f98ab50ca8d3260503653656c961b",
    "pydantic-2.14.4-py3-none-any.whl": "653a2ad9f6d8858529c77c72717d0ea991d6c6837fe683246b2f4b2bbfc3fadc",
    "pydantic_core-2.50.5-cp312-cp312-win_amd64.whl": "baa107902f8e38011a5f79836d905eb6bfaac1d4b0bd09fc86509b711d0b09c8",
    "python_dotenv-1.2.4-py3-none-any.whl": "42269a8a5b3fd54ffa6f3d84b18abed50064717576b4ecf03dc4a55d8aa04fdc",
    "python_multipart-0.0.34-py3-none-any.whl": "ebacd224bd686eee2f9aa1066a657affe07435a185834e05e5235e2e59173e91",
    "qrcode-8.2-py3-none-any.whl": "16e64e0716c14960108e85d853062c9e8bba5ca8252c0b4d0231b9df4060ff4f",
    "starlette-1.10.0-py3-none-any.whl": "478c0ab3b4ced6e82719849c118fa406f0278a3499c1a898cd15cd31bdc38ce4",
    "typing_extensions-4.16.0-py3-none-any.whl": "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
    "typing_inspection-0.4.5-py3-none-any.whl": "bc210535442b39e1bf2805e0c7a17dfd6a4ace760c84c7f7d16245d23a6b1c39",
    "uvicorn-0.54.0-py3-none-any.whl": "505bdb0f318731d45f1f712071fc781a8981f6847a31c902c9f5e652d4f67faf",
}

START = r"""@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
"runtime\python.exe" -B -X utf8 "backend\launch.py"
if errorlevel 1 pause
"""

DEMO = r"""@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not defined TEMP exit /b 1
set "AGRO_DEMO_PATH=%TEMP%\AgroRadar-5-demo-%RANDOM%-%RANDOM%-%RANDOM%"
"runtime\python.exe" -B -X utf8 "backend\demo_farm.py" "%AGRO_DEMO_PATH%" --serve --port 8095
if errorlevel 1 pause
"""

LAUNCH = r'''"""Start the local UI and backend on a single loopback port."""
import os
import threading
import time
import webbrowser
from pathlib import Path

from dotenv import dotenv_values
import uvicorn

root = Path(__file__).resolve().parents[1]
os.chdir(root)
port = int(os.getenv("AGRORADAR_PORTABLE_PORT", "18765"))
if not 1024 <= port <= 65535:
    raise SystemExit("Нужен номер порта от 1024 до 65535.")
data = root / "backend" / "data"
web = root / "frontend" / "dist"
if not (web / "index.html").is_file():
    raise SystemExit("Распакуйте архив полностью, сохранив структуру папок.")
# Keep credentials and integration settings isolated from a development .env.
settings = dotenv_values(root / "settings.env", interpolate=False)
for key in ("DEEPSEEK_API_KEY", "OPENWEATHER_API_KEY", "VITE_YANDEX_MAPS_API_KEY"):
    os.environ[key] = settings.get(key) or ""
os.environ.update(
    AGRORADAR_DATA_DIR=str(data), AGRORADAR_FRONTEND_DIST=str(web),
    AGRORADAR_ADMIN_PASSWORD="", AGRORADAR_AUTO_MONITOR="0", AGRORADAR_SECURE_COOKIES="0",
    AGRORADAR_WIFI_DEMO="1", AGRORADAR_WIFI_PORT=str(port), AGRORADAR_WIFI_IPS="",
    AGRORADAR_EXPERT_PORTABLE="1",
)
from app.auth import admin_password
from app.main import app

admin_password()  # Standard on-device credential. Never print it.
url = f"http://127.0.0.1:{port}/"
server = uvicorn.Server(uvicorn.Config(
    app, host="127.0.0.1", port=port, proxy_headers=False, access_log=False,
    loop="asyncio", http="h11", ws="none", log_level="warning",
))


def show_url():
    while not server.started:
        time.sleep(0.1)
    print(f"AgroRadar AI 5.0   {url}", flush=True)
    print("Логин admin. Пароль находится в файле", data / "admin_access.txt", flush=True)
    print("Остановить сервер — Ctrl+C.", flush=True)
    if os.getenv("AGRORADAR_PORTABLE_NO_BROWSER") != "1":
        webbrowser.open(url)


if __name__ == "__main__":
    threading.Thread(target=show_url, daemon=True).start()
    server.run()
'''

README = """AgroRadar AI 5.0 · Windows 10/11 x64

1. Распакуйте архив целиком в свою папку с правом записи. Выберите короткий путь.
2. Запустите START.cmd двойным щелчком. Оставьте окно открытым.
3. Откроется браузер. Адрес для ручного входа — http://127.0.0.1:18765/
4. Логин admin. При первом запуске программа создаст уникальный пароль
   в backend\\data\\admin_access.txt. Откройте файл в Блокноте и скопируйте пароль.
5. Для остановки нажмите Ctrl+C в окне программы.

Учебный показ
Запустите DEMO.cmd отдельно от START.cmd. Все сведения синтетические.
Для каждого запуска создаётся новая папка %TEMP%\\AgroRadar-5-demo-...
Её полный путь и временные пароли показываются в окне один раз.
Откройте http://127.0.0.1:8095/ вручную. Войдите под одной из ролей.
  admin — администратор
  demo_north и demo_south — агрономы
  demo_lead — руководитель
  demo_read — наблюдатель
Проверьте 20 полей, сезоны, задания и осмотры. Для смены роли нажмите «Выйти».
Для остановки нажмите Ctrl+C. Учебная папка останется во временных файлах.
Рабочая база не изменится. Не вводите реальные сведения в демонстрационный режим.

Сервер доступен только на этом компьютере. Для подключения телефонов используйте
отдельный режим Wi-Fi из исходного проекта. Запускайте одну копию программы.
Если занят порт 18765, закройте прежний экземпляр или укажите свободный порт
через переменную AGRORADAR_PORTABLE_PORT. Черновики привязаны к адресу и порту.

Установка Python и Node.js не требуется. Папка backend\\data содержит рабочие
данные, фотографии и локальные пароли. Храните её в закрытой папке пользователя.
Не передавайте распакованную рабочую копию другим людям. Для резервного
копирования используйте функцию в приложении. Учётные данные сохраните отдельно.
Для обновления распакуйте новый архив в отдельный каталог. После резервного
копирования и остановки обеих программ перенесите прежнюю папку backend\\data
целиком в новую установку до её первого запуска. Старая копия останется у вас.

В комплекте нет API-ключей. Без ключей погода и ответы помощника демонстрационные.
Картографические тайлы и внешние сервисы требуют подключения к интернету.
Для подключения сервисов создайте рядом с START.cmd собственный settings.env.
Допускаются строки OPENWEATHER_API_KEY=, DEEPSEEK_API_KEY= и VITE_YANDEX_MAPS_API_KEY=
с вашими значениями. Учитывайте тарифы поставщиков. Автоматический опрос отключён.

Программные компоненты и лицензии
CPython 3.12.10 x64 — runtime\\LICENSE.txt
Библиотеки Python — runtime\\site, каталоги *.dist-info
Библиотеки интерфейса — FRONTEND-LICENSES.txt
"""


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def dependencies(cache: Path):
    cache.mkdir(parents=True, exist_ok=True)
    python = cache / EMBED
    if not python.is_file():
        with urllib.request.urlopen(f"https://www.python.org/ftp/python/3.12.10/{EMBED}", timeout=90) as response:
            content = response.read()
        if hashlib.sha256(content).hexdigest() != EMBED_SHA256:
            raise ValueError("Invalid embedded CPython download")
        python.write_bytes(content)
    if digest(python) != EMBED_SHA256:
        raise ValueError("Invalid embedded CPython cache")
    wheels = cache / "wheels"
    wheels.mkdir(exist_ok=True)
    lock = {n.split("-")[0].replace("_", "-"): n.split("-")[1] for n in WHEELS}
    for spec in (ROOT / "backend/requirements.txt").read_text().splitlines():
        if spec and not spec.startswith("#"):
            name, version = spec.replace("[standard]", "").split("==")
            if lock.get(name.lower()) != version:
                raise ValueError(f"Update Windows wheel lock for {name}")
    if not all((wheels / n).is_file() for n in WHEELS):
        requirements = cache / "windows.lock"
        requirements.write_text("".join(
            f"{n.split('-')[0]}=={n.split('-')[1]} --hash=sha256:{checksum}\n"
            for n, checksum in WHEELS.items()), encoding="ascii")
        subprocess.run([sys.executable, "-m", "pip", "download", "--platform", "win_amd64",
                        "--python-version", "3.12", "--abi", "cp312", "--implementation", "cp",
                        "--no-deps", "--only-binary=:all:", "--require-hashes", "--dest", str(wheels),
                        "-r", str(requirements)], check=True)
    for name, checksum in WHEELS.items():
        if digest(wheels / name) != checksum:
            raise ValueError(f"Invalid wheel {name}")
    return python, wheels


def frontend_licenses():
    frontend = ROOT / "frontend"
    packages = json.loads((frontend / "package-lock.json").read_text())["packages"]
    for path, meta in sorted(packages.items()):
        if not path or meta.get("dev") or not (frontend / path).is_dir():
            continue
        yield f"{path} {meta['version']}  {meta.get('license', '')}"
        for f in sorted((frontend / path).iterdir()):
            if f.is_file() and f.name.lower().startswith(("license", "copying", "notice")):
                yield f.read_text(encoding="utf-8", errors="replace")


def build(cache: Path, output: Path, use_dist: bool) -> None:
    python, wheels = dependencies(cache)
    if not use_dist:
        subprocess.run([shutil.which("npm") or "npm", "run", "build"], cwd=ROOT / "frontend",
                       env={**os.environ, "VITE_YANDEX_MAPS_API_KEY": ""}, check=True)
    dist = ROOT / "frontend/dist"
    if not (dist / "index.html").is_file():
        raise FileNotFoundError("Run npm ci && npm run build in frontend")
    output.parent.mkdir(exist_ok=True, parents=True)
    seen = set()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp) / output.name
        with ZipFile(target, "w") as archive:
            def add(name: str, data: bytes):
                if ("\\" in name or name.startswith("/") or ".." in name.split("/")
                        or ":" in name or name.lower() in seen):
                    raise ValueError(f"Bad or repeated archive entry {name}")
                if name.lower().endswith((".exe", ".dll", ".pyd")):
                    pe = struct.unpack_from("<I", data, 60)[0]
                    if data[:2] != b"MZ" or data[pe:pe+6] != b"PE\0\0\x64\x86":
                        raise ValueError(f"Not a Windows x64 binary: {name}")
                seen.add(name.lower())
                archive.writestr(ZipInfo(NAME + "/" + name), data, compress_type=ZIP_DEFLATED, compresslevel=6)

            with ZipFile(python) as base:
                for name in sorted(base.namelist()):
                    if name != "python312._pth":
                        add("runtime/" + name, base.read(name))
            add("runtime/python312._pth", b"python312.zip\r\n.\r\nsite\r\n..\\backend\r\n")
            for filename in WHEELS:
                with ZipFile(wheels / filename) as wheel:
                    for name in sorted(wheel.namelist()):
                        if ".data/" in name:
                            raise ValueError(f"Wheel requires relocation: {name}")
                        if not name.endswith("/"):
                            add("runtime/site/" + name, wheel.read(name))
            add("START.cmd", START.replace("\n", "\r\n").encode("ascii"))
            add("DEMO.cmd", DEMO.replace("\n", "\r\n").encode("ascii"))
            add("backend/demo_farm.py", (ROOT / "backend/demo_farm.py").read_bytes())
            add("README.txt", README.replace("\n", "\r\n").encode("utf-8-sig"))
            add("FRONTEND-LICENSES.txt", "\n\n".join(frontend_licenses()).encode("utf-8"))
            add("backend/launch.py", LAUNCH.encode("utf-8"))
            app = ROOT / "backend/app"
            for f in [*sorted(app.glob("*.py")), app / "agrorisk_research.json"]:
                if f.is_symlink() or f.name.startswith("."):
                    raise ValueError(f"Unexpected source file {f}")
                add("backend/app/" + f.name, f.read_bytes())
            for f in sorted(dist.rglob("*")):
                if not f.is_file():
                    continue
                rel = f.relative_to(dist).as_posix()
                if f.is_symlink() or not re.fullmatch(r"index\.html|favicon\.svg|assets/[\w.-]+\.(js|css)", rel):
                    raise ValueError(f"Unexpected frontend file {rel}")
                data = f.read_bytes()
                if re.search(rb"\bsk-[a-zA-Z0-9]{28,}\b|\b[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}\b", data):
                    raise ValueError("Possible API credential in compiled assets")
                add("frontend/dist/" + rel, data)
        with ZipFile(target) as built:
            if built.testzip():
                raise ValueError("Corrupt ZIP")
        target.replace(output)
    print(f"{output}  {len(seen)} files  {output.stat().st_size} bytes  sha256={digest(output)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "dist/windows-cache")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / (NAME + ".zip"))
    parser.add_argument("--use-dist", action="store_true")
    args = parser.parse_args()
    build(args.cache, args.output, args.use_dist)
