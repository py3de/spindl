"""Download the Bosch CNC_Machining dataset and pin it.

    python -m pipelines.c_machine.download            # shallow clone (~0.9 GB) into data/raw/cnc/, write the lock file
    python -m pipelines.c_machine.download --verify   # check the files against data/manifests/cnc.lock.json

The lock file records the commit and the SHA-256 of every run file, so the features (part C) can always
be traced back to the exact data they were computed from.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from spindl import paths
from spindl.manifest import load_cnc, sha256_file

from .naming import parse_run

REPO_DIR = paths.RAW_CNC / "CNC_Machining"
LOCK = paths.MANIFESTS / "cnc.lock.json"


def clone(url: str) -> str:
    paths.RAW_CNC.mkdir(parents=True, exist_ok=True)
    if not (REPO_DIR / ".git").exists():
        subprocess.run(["git", "clone", "--depth", "1", url, str(REPO_DIR)], check=True)
    return subprocess.run(["git", "-C", str(REPO_DIR), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()


def scan(data_dir: Path) -> list[dict]:
    files = []
    for f in sorted(data_dir.rglob("*.h5")):
        r = parse_run(f)
        files.append({"path": f.relative_to(data_dir).as_posix(), "sha256": sha256_file(f), "bytes": f.stat().st_size,
                      "machine": r.machine_id, "label": r.label})
    return files


def summary(files: list[dict]) -> dict:
    return {"runs": len(files), "bytes": sum(f["bytes"] for f in files),
            "by_machine_label": dict(sorted(Counter(f"{f['machine']}/{f['label']}" for f in files).items()))}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    man = load_cnc()
    data_dir = REPO_DIR / man["data_folder"]
    if a.verify:
        if not LOCK.exists():
            print("no lock file yet; run without --verify first")
            return 1
        lock = json.loads(LOCK.read_text())
        expected = {f["path"]: f["sha256"] for f in lock["files"]}
        actual = {f["path"]: f["sha256"] for f in scan(data_dir)}
        missing = sorted(set(expected) - set(actual))
        changed = sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p])
        extra = sorted(set(actual) - set(expected))
        print(f"{len(expected) - len(missing) - len(changed)}/{len(expected)} run files verified "
              f"(commit {lock['commit'][:10]}); missing {len(missing)}, changed {len(changed)}, extra {len(extra)}")
        return 1 if missing or changed else 0
    commit = clone(man["repository"])
    files = scan(data_dir)
    LOCK.write_text(json.dumps({"repository": man["repository"], "commit": commit, "summary": summary(files),
                                "files": files}, indent=1))
    print(f"commit {commit[:10]}: {json.dumps(summary(files), indent=1)}\nwrote {LOCK.relative_to(paths.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
