"""Compare two real loopback servers backed by the same private PostgreSQL cluster."""

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import httpx
from prometheus_client.parser import text_string_to_metric_families
from workload import CASES, LOCAL_SECRET, ROUTE, SCRAPE_TOKEN, expected, headers, params

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
BASE = "1fb2c346448b5d71cc9096438e179815da0fb4ac"
MODEL = Path("domain/models/transaction.py")
N = 25
ROUNDS = 6


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stats(samples):
    return {
        "n": len(samples),
        "p50_ms": statistics.median(samples),
        "p95_ms": sorted(samples)[math.ceil(0.95 * len(samples)) - 1],
    }


def snapshot(dst):
    paths = {}
    for package in ("api", "app", "core", "domain", "infrastructure", "database"):
        src = REPO / "backend" / package
        for filename in sorted(src.rglob("*.py")):
            rel = filename.relative_to(REPO / "backend")
            if "graphify-out" in rel.parts or "__pycache__" in rel.parts:
                continue
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(filename, dst / rel)
            paths[str(rel)] = digest((dst / rel).read_bytes())
    return paths


def env(appdir, sockdir, pg_port):
    return {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(appdir),
        "TZ": "Asia/Taipei",
        "DATABASE_URL": f"postgresql+asyncpg://kiro_eval@/kiro_summary_eval?host={sockdir}&port={pg_port}",
        "SECRET_KEY": LOCAL_SECRET,
        "INTERNAL_API_TOKEN": SCRAPE_TOKEN,
        "APP_ENVIRONMENT": "development",
        "APP_DEBUG": "false",
        "LOG_LEVEL": "INFO",
        "PYTHONWARNINGS": "ignore::DeprecationWarning",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def diagnostic(mode, appdir, environment):
    out = subprocess.check_output(
        [sys.executable, str(HERE / "inspect_db.py"), mode],
        cwd=appdir,
        env=environment,
        text=True,
    )
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


def server(stack, appdir, environment):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    logfile = stack.enter_context((appdir.parent / (appdir.name + ".log")).open("w"))
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--lifespan",
            "off",
            "--loop",
            "asyncio",
            "--http",
            "h11",
            "--ws",
            "none",
            "--no-access-log",
        ],
        cwd=appdir,
        env=environment,
        stdout=logfile,
        stderr=logfile,
    )

    def stop():
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    stack.callback(stop)
    client = stack.enter_context(
        httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10)
    )
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                (appdir.parent / (appdir.name + ".log")).read_text()[-1800:]
            )
        try:
            if client.get("/api/v1/test", timeout=0.5).status_code == 200:
                return client
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise RuntimeError(
        "Local Uvicorn did not become ready: " + Path(logfile.name).read_text()[-1200:]
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("socket_dir", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pg-port", type=int, default=55437)
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Create tables in a new, empty evaluation DB",
    )
    args = parser.parse_args()
    sockdir = args.socket_dir.resolve()
    assert (sockdir / f".s.PGSQL.{args.pg_port}").is_socket()
    if args.output.exists():
        raise SystemExit("Choose a new evidence file.")
    with tempfile.TemporaryDirectory(prefix="kiro-ab-") as tmp, ExitStack() as stack:
        after, before = (Path(tmp) / name for name in ("after", "before"))
        hashes = snapshot(after)
        shutil.copytree(after, before)
        original = subprocess.check_output(
            ["git", "-C", str(REPO), "show", f"{BASE}:backend/{MODEL}"]
        )
        (before / MODEL).write_bytes(original)
        evidence = {
            "baseline_revision": BASE,
            "baseline_model_sha256": digest(original),
            "candidate_source_hashes": hashes,
            "python": sys.version.split()[0],
            "os": platform.platform(),
            "packages": {
                p: importlib.metadata.version(p)
                for p in (
                    "fastapi",
                    "uvicorn",
                    "httpx",
                    "sqlalchemy",
                    "asyncpg",
                    "prometheus-client",
                )
            },
            "n_per_round": N,
            "rounds": [],
            "profile": {},
            "parity": {},
        }
        dirs = {"before": before, "after": after}
        envs = {v: env(d, sockdir, args.pg_port) for v, d in dirs.items()}
        if args.seed:
            evidence["fixture"] = diagnostic("seed", after, envs["after"])[0]
        clients = {}
        for variant, directory in dirs.items():
            evidence["profile"][variant] = diagnostic(
                "profile", directory, envs[variant]
            )
            clients[variant] = server(stack, directory, envs[variant])
        cases = {}
        for key, (account, start, end) in CASES.items():
            options = dict(headers=headers(account), params=params(start, end))
            bodies = [client.get(ROUTE, **options) for client in clients.values()]
            oracle = expected(account, start, end)
            assert all(r.status_code == 200 and r.json() == oracle for r in bodies), key
            assert bodies[0].content == bodies[1].content, key
            cases[key] = (options, bodies[0].content)
            evidence["parity"][key] = {
                "sha256": digest(bodies[0].content),
                "summary": oracle,
            }
        for key in ("100", "10k"):
            options, body = cases[key]
            for _ in range(5):
                for client in clients.values():
                    response = client.get(ROUTE, **options)
                    assert response.is_success and response.content == body
        for round_no in range(ROUNDS):
            order = ("before", "after") if round_no % 2 == 0 else ("after", "before")
            block = {"order": order, "cases": {}}
            for key in (("100", "10k") if round_no % 2 == 0 else ("10k", "100")):
                options, body = cases[key]
                block["cases"][key] = {}
                for variant in order:
                    samples = []
                    for _ in range(N):
                        started = time.perf_counter_ns()
                        response = clients[variant].get(ROUTE, **options)
                        samples.append((time.perf_counter_ns() - started) / 1e6)
                        assert response.status_code == 200 and response.content == body
                    block["cases"][key][variant] = {
                        "samples_ms": samples,
                        **stats(samples),
                    }
            evidence["rounds"].append(block)
            print(f"Finished paired round {round_no + 1}/{ROUNDS}", flush=True)
        evidence["pooled"] = {
            k: {
                v: stats(
                    [
                        sample
                        for r in evidence["rounds"]
                        for sample in r["cases"][k][v]["samples_ms"]
                    ]
                )
                for v in dirs
            }
            for k in ("100", "10k")
        }
        evidence["prometheus_readback"] = {}
        for variant, client in clients.items():
            scrape = client.get(
                "/internal/metrics", headers={"X-Internal-Token": SCRAPE_TOKEN}
            )
            scrape.raise_for_status()
            samples = {
                s.name: s.value
                for family in text_string_to_metric_families(scrape.text)
                for s in family.samples
                if s.labels.get("route") == ROUTE
                and s.name
                in {"kiro_http_requests_total", "kiro_http_db_statements_total"}
            }
            total_requests = len(CASES) + 2 * (5 + N * ROUNDS)
            assert samples["kiro_http_requests_total"] == total_requests
            assert samples["kiro_http_db_statements_total"] == 2 * total_requests
            evidence["prometheus_readback"][variant] = samples
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps(evidence["pooled"], indent=2))


if __name__ == "__main__":
    main()
