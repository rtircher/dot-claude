"""Run the test modules in parallel processes: python3 plugins/quests/tests/run.py [-j JOBS]"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Slowest modules, longest first, with the number of processes to spread each over. A module
# missing here still runs, after these.
SLOWEST = {"test_cli": 4, "test_hooks": 2, "test_sync": 1, "test_landed": 1, "test_activity": 1,
           "test_migrate": 1}


def test_ids(suite) -> list[str]:
    return [i for t in suite for i in (test_ids(t) if isinstance(t, unittest.TestSuite) else [t.id()])]


def units(root: Path) -> list[tuple[str, list[str]]]:
    """(label, unittest arguments) for each process, in start order."""
    found = sorted(p.stem for p in (root / "tests").glob("test_*.py"))
    out = []
    for name in [*(m for m in SLOWEST if m in found), *(m for m in found if m not in SLOWEST)]:
        module, parts = f"tests.{name}", SLOWEST.get(name, 1)
        if parts > 1:
            loader = unittest.TestLoader()
            ids = test_ids(loader.loadTestsFromName(module))
            if not loader.errors and len(ids) >= parts:
                out += [(f"{name} {i + 1}/{parts}", ids[i::parts]) for i in range(parts)]
                continue
        out.append((name, [module]))
    return out


def run_unit(root: Path, args: list[str]) -> tuple[bool, int, float, str]:
    start = time.monotonic()
    p = subprocess.run([sys.executable, "-m", "unittest", *args], cwd=root, text=True, errors="replace",
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    ran = re.findall(r"^Ran (\d+) tests? in ", p.stdout, re.M)
    count = int(ran[-1]) if ran else 0
    # Before Python 3.12 unittest exits 0 when it finds no tests.
    return p.returncode == 0 and count > 0, count, time.monotonic() - start, p.stdout


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(description="Run the test modules in parallel processes.")
    ap.add_argument("-j", "--jobs", type=int, default=min(4, os.cpu_count() or 1),
                    help="processes at once (default: %(default)s)")
    jobs = max(1, ap.parse_args(argv).jobs)
    start = time.monotonic()
    times, failed, total = [], [], 0
    with ThreadPoolExecutor(jobs) as pool:
        running = {pool.submit(run_unit, root, args): label for label, args in units(root)}
        try:
            for done in as_completed(running):
                label = running[done]
                ok, count, seconds, output = done.result()
                total += count
                times.append((seconds, label))
                print(f"{'ok  ' if ok else 'FAIL'} {label}: {count} tests, {seconds:.1f} s", flush=True)
                if not ok:
                    failed.append(label)
                    print(output, flush=True)
        except KeyboardInterrupt:
            pool.shutdown(cancel_futures=True)
            raise
    print("Slowest:", ", ".join(f"{label} {s:.1f} s" for s, label in sorted(times, reverse=True)[:5]))
    print(f"Ran {total} tests in {time.monotonic() - start:.1f} s, {jobs} at once")
    if failed or not total:
        print("FAILED:", ", ".join(failed) or "no tests found")
        return 1
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
