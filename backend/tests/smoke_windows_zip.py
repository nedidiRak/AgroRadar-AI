"""Start both launchers from a disposable extraction on a native Windows runner."""
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from zipfile import ZipFile

NAME = "AgroRadar-5-Windows-x64"
ROOT = Path(__file__).resolve().parents[2]


def check_launch(folder: Path, script: str, port: int):
    demo = script == "DEMO.cmd"
    env = dict(os.environ, TEMP=str(folder.parent), AGRORADAR_PORTABLE_PORT=str(port),
               AGRORADAR_PORTABLE_NO_BROWSER="1", AGRORADAR_WATER_CONTEXT="0")
    log = folder.parent / (script+".log")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(endpoint, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}"+endpoint, data=data,
                                      headers={"Content-Type":"application/json", **(headers or {})})
        with opener.open(req, timeout=6) as reply:
            if "application/json" in reply.headers.get("Content-Type",""):
                return json.load(reply)
            return reply.read()

    with log.open("wb") as stream:
        process = subprocess.Popen(["cmd.exe", "/d", "/c", script], cwd=folder, env=env,
                                   stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT)
        try:
            for _ in range(120):
                if process.poll() is not None:
                    # Only print the exception. Demo command outputs private test credentials.
                    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
                    errors = [l for l in lines if "Error:" in l or "Exception:" in l]
                    raise RuntimeError(f"{script} stopped with {process.returncode}. {errors[-2:]}")
                try:
                    health = request("/api/health")
                    assert health["version"] == "5.0.0"
                    break
                except (OSError, urllib.error.URLError):
                    time.sleep(.25)
            else:
                raise TimeoutError(script)
            assert b'id="root"' in request("/")
            data = next(folder.parent.glob("AgroRadar-5-demo-*")) if demo else folder/"backend"/"data"
            password = (data/"admin_access.txt").read_text(encoding="utf-8").strip()
            session = request("/api/auth/login", {"username":"admin","password":password})
            assert session["role"] == "admin"
            assert len(request("/api/fields")) == (20 if demo else 4)
            assert len(request("/api/auth/users")["users"]) == (4 if demo else 0)
            if not demo:
                request("/api/fields/1/seasons", {"year":2026,"crop":"Ячмень"},
                        {"X-Agro-CSRF":session["csrf_token"]})
                assert request("/api/operations/overview")["totals"]["active"] == 1
            assert b"AgroRadar" in request("/api/reports/v5/farm")
            assert request("/api/admin/backup")[:2] == b"PK"
        finally:
            if process.poll() is None:
                subprocess.run(["taskkill.exe","/PID",str(process.pid),"/T","/F"], check=True,
                               stdout=subprocess.DEVNULL)
            process.wait(timeout=15)
    print("PASS", script, "SPA, login, fields, accounts, farm report, backup")


def main():
    archive = ROOT / "dist" / (NAME+".zip")
    print("Package SHA-256", hashlib.sha256(archive.read_bytes()).hexdigest())
    # Keep paths short so CI also represents machines without long path support.
    with tempfile.TemporaryDirectory(prefix="agro-") as tmp:
        with ZipFile(archive) as source:
            assert source.testzip() is None
            source.extractall(tmp)
        folder = Path(tmp)/NAME
        assert not (folder/"backend"/"data").exists()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        check_launch(folder, "START.cmd", port)
        db = folder/"backend"/"data"/"monitoring.sqlite3"
        original = db.read_bytes()
        check_launch(folder, "DEMO.cmd", 8095)
        assert db.read_bytes() == original
        print("PASS independent demo data")


if __name__ == "__main__":
    main()
