"""Get the manuals into data/raw/manuals/ and check them against the manifest.

The PDFs are copyrighted, so they are not in the repository. Download them from the official sources
listed in data/manifests/manuals.yaml, then:

    python -m pipelines.b_documents.download --from ~/Downloads   # finds the manuals by checksum, copies them
    python -m pipelines.b_documents.download --verify             # reports present / missing / changed files

Files are matched by SHA-256, so their names in the download folder don't matter, duplicates are
ignored, and a newer edition (different checksum) is reported instead of silently used.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from spindl import paths
from spindl.manifest import check_manuals, load_manuals, sha256_file


def collect(src: Path) -> tuple[list[str], list[str]]:
    """Copy every manifest manual found under src. Returns (copied, unknown pdf files)."""
    by_sha = {m.sha256: m for m in load_manuals()}
    paths.RAW_MANUALS.mkdir(parents=True, exist_ok=True)
    copied, unknown = [], []
    for f in sorted(src.rglob("*")):
        if not f.is_file() or f.suffix.lower() != ".pdf":
            continue
        m = by_sha.get(sha256_file(f))
        if m is None:
            unknown.append(f.name)
            continue
        if not m.path.exists():
            shutil.copy2(f, m.path)
            copied.append(m.file)
    return copied, unknown


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", type=Path, help="folder with downloaded PDFs (searched recursively)")
    ap.add_argument("--verify", action="store_true", help="check data/raw/manuals against the manifest")
    a = ap.parse_args()
    manuals = load_manuals()
    if a.src:
        copied, unknown = collect(a.src.expanduser())
        print(f"copied {len(copied)} manual(s) into {paths.RAW_MANUALS}")
        if unknown:
            print(f"{len(unknown)} PDF(s) not in the manifest (other edition or other document), ignored:")
            for u in unknown[:20]:
                print("  ", u)
    state = check_manuals(manuals)
    print(f"\n{len(state['ok'])}/{len(manuals)} manuals present and verified")
    for kind in ("missing", "mismatch"):
        if state[kind]:
            print(f"{kind} ({len(state[kind])}):")
            for f in state[kind]:
                m = next(x for x in manuals if x.file == f)
                print(f"  {m.doc_id:<20} {m.language:<5} {m.title}\n  {'':<20} source: {m.source}")
    return 1 if (a.verify and (state["missing"] or state["mismatch"])) else 0


if __name__ == "__main__":
    sys.exit(main())
