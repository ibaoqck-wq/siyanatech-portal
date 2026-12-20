"""Exercise concurrent regional writes and reads on a disposable local Gunicorn instance."""
import argparse
import concurrent.futures
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import socket
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import HTTPCookieProcessor, Request, build_opener

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from siyana import create_app  # noqa: E402
from siyana.auth import create_user  # noqa: E402
from siyana.core import get_db, write  # noqa: E402


def exchange(opener, origin, path, payload=None, csrf=None):
    headers = {"Accept": "application/json"}
    if payload is not None:
        headers.update({"Content-Type": "application/json", "Origin": origin})
    if csrf:
        headers["X-CSRF-Token"] = csrf
    start = time.perf_counter()
    data = json.dumps(payload).encode() if payload is not None else None
    with opener.open(Request(origin + path, data=data, headers=headers), timeout=12) as response:
        result = json.load(response)
    return result, (time.perf_counter() - start) * 1000


def worker(origin, number, operations, password):
    client = build_opener(HTTPCookieProcessor(CookieJar()))
    session, _ = exchange(client, origin, "/api/auth/login", {"username": f"load-{number}", "password": password})
    region = f"LOAD-{number % 4}"
    writes, reads = [], []
    for index in range(operations):
        order, latency = exchange(client, origin, "/api/tickets", {
            "id": f"LOAD-{number}-{index}", "region": region, "school": f"School {number % 4}",
            "device": f"Mock device {number}-{index}", "supervisor": "Synthetic submitter", "sla": "Medium",
        }, session["csrfToken"])
        assert "error" not in order
        writes.append(latency)
        result, latency = exchange(client, origin, "/api/tickets")
        assert result["tickets"] and all(ticket["region"] == region for ticket in result["tickets"])
        reads.append(latency)
    return writes, reads


def describe(values):
    ordered = sorted(round(value, 1) for value in values)
    return {"n": len(ordered), "median_ms": round(statistics.median(ordered), 1),
            "p95_ms": ordered[(len(ordered) * 95 + 99) // 100 - 1]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=12, choices=range(1, 25), metavar="1..24")
    parser.add_argument("--operations", type=int, default=10, choices=range(1, 41), metavar="1..40")
    args = parser.parse_args()
    key = Fernet.generate_key().decode()
    password = secrets.token_urlsafe(24)
    with TemporaryDirectory(prefix="siyana-load-") as folder:
        path = Path(folder) / "load.db"
        fixture = create_app({"TESTING": True, "INIT_DB": True, "DATABASE": str(path)})
        with fixture.app_context():
            with write() as db:
                for region in range(4):
                    identifier = db.execute("INSERT INTO regions(name) VALUES (?)", (f"LOAD-{region}",)).lastrowid
                    db.execute("INSERT INTO schools(region_id, name) VALUES (?, ?)", (identifier, f"School {region}"))
            for number in range(args.clients):
                create_user(f"load-{number}", password, f"Synthetic user {number}", "supervisor", f"LOAD-{number % 4}")

        with socket.socket() as allocate:
            allocate.bind(("127.0.0.1", 0))
            port = allocate.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        env = dict(os.environ, SIYANA_DATABASE=str(path), SIYANA_MFA_KEY=key, SIYANA_DEV="1", SIYANA_ORIGIN=origin)
        with open(Path(folder) / "gunicorn.log", "w", encoding="utf-8") as log:
            server = subprocess.Popen(
                [sys.executable, "-m", "gunicorn", "--bind", f"127.0.0.1:{port}", "--workers", "2",
                 "--threads", "4", "siyana:create_app()"], cwd=ROOT, env=env, stdout=log, stderr=log,
            )
            try:
                for _ in range(60):
                    try:
                        exchange(build_opener(), origin, "/health")
                        break
                    except OSError:
                        if server.poll() is not None:
                            raise RuntimeError("Local test server failed")
                        time.sleep(0.1)
                else:
                    raise RuntimeError("Local test server did not become ready")
                with concurrent.futures.ThreadPoolExecutor(max_workers=args.clients) as threads:
                    results = list(threads.map(lambda number: worker(origin, number, args.operations, password),
                                               range(args.clients)))
            finally:
                server.terminate()
                server.wait(timeout=20)
        with fixture.app_context():
            db = get_db()
            written = db.execute("SELECT count(*), count(DISTINCT order_id) FROM tickets").fetchone()
            assert tuple(written) == (args.clients * args.operations,) * 2
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert db.execute("PRAGMA foreign_key_check").fetchone() is None
        print(json.dumps({
            "clients": args.clients, "gunicorn_workers": 2, "threads_per_worker": 4,
            "writes": describe([duration for writes, _ in results for duration in writes]),
            "scoped_reads": describe([duration for _, reads in results for duration in reads]),
            "lost_or_duplicate_orders": 0, "integrity_check": "ok",
        }, indent=2))


if __name__ == "__main__":
    main()
