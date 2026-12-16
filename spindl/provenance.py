"""Provenance (Phase 0.4), modelled on W3C PROV: entities were derived from entities by activities, and
every activity records its agent (connector or detector, with configuration) and the code version.

Entity IDs used across Spindl:
    item:<source_id>/<item_key>   an item as it exists in its source system
    object:<sha256>               immutable raw content in the bronze store
    silver:<sha256>               governed (redacted) text derived from a raw object
    doc:<doc_id>                  a logical document; version:<doc_id>@<label> one of its versions
"""
from __future__ import annotations

import subprocess
from functools import lru_cache

from . import paths

RELATIONS = {"wasDerivedFrom", "specializationOf", "alternateOf", "wasRevisionOf"}


@lru_cache(maxsize=1)
def code_version() -> str:
    """Git commit of the running code, with '+dirty' for uncommitted changes; 'unknown' outside git."""
    try:
        run = lambda *a: subprocess.run(["git", "-C", str(paths.ROOT), *a], capture_output=True, text=True,  # noqa: E731
                                        check=True).stdout.strip()
        commit = run("rev-parse", "--short=12", "HEAD")
        dirty = run("status", "--porcelain", "--untracked-files=no")
        return commit + ("+dirty" if dirty else "")
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return "unknown"


def record_activity(db, activity_id: str, kind: str, agent: str, started, finished, summary: str = "",
                    policy_version: str | None = None) -> None:
    db.execute("INSERT OR REPLACE INTO activities VALUES (?,?,?,?,?,?,?,?)",
               [activity_id, kind, agent, code_version(), policy_version, started, finished, summary])


def link(db, child: str, parent: str, relation: str, activity_id: str, at) -> None:
    if relation not in RELATIONS:
        raise ValueError(f"unknown relation {relation}")
    db.execute("INSERT INTO lineage VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
               [child, parent, relation, activity_id, at])
