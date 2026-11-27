"""Offline HTTP status polling benchmark against the frozen pre-change route."""

import argparse
import hashlib
import importlib.util
import json
import math
import platform
import random
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from reprolab.core import Settings
from reprolab.store import Store
from reprolab.viewer import create_app


def load_baseline():
    path = Path(__file__).parent / "performance/baseline/viewer.py"
    spec = importlib.util.spec_from_file_location("viewer_before", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Route-only baseline, sharing identical templates/static assets and dependencies.
    module.__file__ = __import__("reprolab.viewer", fromlist=["x"]).__file__
    return module.create_app, hashlib.sha256(path.read_bytes()).hexdigest()


def describe(values):
    return {
        "p50_ms": statistics.median(values),
        "p95_ms": sorted(values)[math.ceil(len(values) * 0.95) - 1],
        "raw_ms": values,
    }


def measure(total, samples, baseline):
    with tempfile.TemporaryDirectory(prefix="reprolab-benchmark-") as directory:
        stores = {}
        for variant in ["before", "after"]:
            store = Store(Settings(home=Path(directory) / variant))
            run = "abcdef123456"
            with store.connect() as db:
                if variant == "before":
                    db.execute("DROP INDEX events_run_seq")
                    db.execute("DROP INDEX events_run_at")
                db.execute(
                    "INSERT INTO runs(id,created,status,request,spec,config) VALUES(?,?,?,?,?,?)",
                    (run, "2026-11-01", "running", "benchmark", "{}", "{}"),
                )
                db.executemany(
                    "INSERT INTO events(run_id,at,kind,value) VALUES(?,?,?,?)",
                    (
                        (
                            run if i % 100 == 0 else f"{i % 100:012d}",
                            f"2026-11-{1 + i % 25:02}",
                            "tool",
                            '{"ok":true}',
                        )
                        for i in range(total)
                    ),
                )
            stores[variant] = store
        with (
            TestClient(baseline(stores["before"])) as before,
            TestClient(create_app(stores["after"])) as after,
        ):
            url = f"/runs/{run}/status"
            assert before.get(url).json() == after.get(url).json()
            measurements = {"before": [], "after": []}
            randomizer = random.Random(26)
            for i in range(samples + 10):
                order = [("before", before), ("after", after)]
                randomizer.shuffle(order)
                for name, client in order:
                    started = time.perf_counter_ns()
                    response = client.get(url)
                    elapsed = (time.perf_counter_ns() - started) / 1e6
                    assert response.status_code == 200
                    if i >= 10:
                        measurements[name].append(elapsed)
        stats = {k: describe(v) for k, v in measurements.items()}
        saved = stats["before"]["p50_ms"] - stats["after"]["p50_ms"]
        with stores["after"].connect() as db:
            plans = {
                field: [
                    row[3]
                    for row in db.execute(
                        f"EXPLAIN QUERY PLAN SELECT MAX({field}) FROM events WHERE run_id=?", (run,)
                    )
                ]
                for field in ["seq", "at"]
            }
        return {
            "total_events": total,
            "runs": 100,
            "target_events": total // 100,
            "samples_per_variant": samples,
            "warmup_pairs": 10,
            "semantic_equal": True,
            **stats,
            "p50_saved_ms": saved,
            "p50_reduction_percent": 100 * saved / stats["before"]["p50_ms"],
            "query_plans_after": plans,
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=60)
    args = parser.parse_args()
    if args.samples < 20:
        parser.error("use at least 20 measured pairs")
    if args.out.exists():
        parser.error("output already exists; choose a new path")
    baseline, sha = load_baseline()
    report = {
        "scope": "local synthetic event history; full HTTP status response via FastAPI TestClient; warm OS cache",
        "excludes": ["network transport", "Docker execution", "model inference", "index migration time"],
        "platform": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "baseline_sha256": sha,
        "random_seed": 26,
        "candidate_sha256": hashlib.sha256(
            Path(__import__("reprolab.viewer", fromlist=["x"]).__file__).read_bytes()
        ).hexdigest(),
        "cases": [measure(n, args.samples, baseline) for n in [1000, 10000, 100000]],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(
        json.dumps(
            [
                {k: c[k] for k in ["total_events", "p50_saved_ms", "p50_reduction_percent"]}
                | {"before_p50": c["before"]["p50_ms"], "after_p50": c["after"]["p50_ms"]}
                for c in report["cases"]
            ],
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
