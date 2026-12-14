import hashlib
from datetime import date
from pathlib import Path

import pytest

import pipelines.b_documents.download as dl
from pipelines.c_machine.naming import parse_run
from spindl import manifest, paths


@pytest.fixture()
def fake_manuals(tmp_path, monkeypatch):
    """Two fake manuals in a temporary manifest; their content defines their checksum."""
    raw = tmp_path / "raw"
    monkeypatch.setattr(paths, "RAW_MANUALS", raw)
    docs = []
    for i, name in enumerate(["A.pdf", "B.pdf"]):
        body = f"%PDF fake manual {i}".encode()
        docs.append((name, body, hashlib.sha256(body).hexdigest()))
    ms = [manifest.Manual(doc_id=f"D{i}", title="t", publisher="p", family="f", product="P", doc_type="x",
                          language="en", edition="01", pages=1, file=n, sha256=s, source="s")
          for i, (n, _, s) in enumerate(docs)]
    monkeypatch.setattr(dl, "load_manuals", lambda: ms)
    return ms, docs


def test_collect_matches_by_checksum_not_name(tmp_path, fake_manuals):
    ms, docs = fake_manuals
    downloads = tmp_path / "Downloads" / "sub"
    downloads.mkdir(parents=True)
    (downloads / "weird name (1).pdf").write_bytes(docs[0][1])   # renamed download of A
    (downloads / "copy.pdf").write_bytes(docs[0][1])             # duplicate of A
    (downloads / "other.pdf").write_bytes(b"%PDF something else") # not in the manifest
    copied, unknown = dl.collect(tmp_path / "Downloads")
    assert copied == ["A.pdf"] and unknown == ["other.pdf"]
    state = manifest.check_manuals(ms)
    assert state == {"ok": ["A.pdf"], "missing": ["B.pdf"], "mismatch": []}


def test_changed_file_is_reported_as_mismatch(tmp_path, fake_manuals):
    ms, docs = fake_manuals
    paths.RAW_MANUALS.mkdir(parents=True)
    (paths.RAW_MANUALS / "B.pdf").write_bytes(b"%PDF newer edition")
    assert manifest.check_manuals(ms)["mismatch"] == ["B.pdf"]


def test_parse_run_file_names():
    r = parse_run(Path("data/M02/OP03/bad/M02_Aug_2019_OP03_000.h5"))
    assert (r.run_id, r.machine_id, r.process_id, r.timeframe, r.period_start, r.label) == \
        ("M02_Aug_2019_OP03_000", "M02", "OP03", "Aug_2019", date(2019, 8, 1), "bad")


@pytest.mark.parametrize("bad", ["data/M02/OP03/bad/M02_Aug_2019_OP03.h5",       # no example number
                                 "data/M02/OP03/meh/M02_Aug_2019_OP03_000.h5",   # unknown label
                                 "data/M01/OP03/bad/M02_Aug_2019_OP03_000.h5",   # folder and name disagree
                                 "data/M02/OP03/bad/M02_Foo_2019_OP03_000.h5"])  # unknown month
def test_parse_run_rejects_bad_names(bad):
    with pytest.raises(ValueError):
        parse_run(Path(bad))



def test_lock_paths_use_forward_slashes():
    """The lock file must be identical on Windows and Linux."""
    import json
    lock = json.loads((paths.ROOT / "data/manifests/cnc.lock.json").read_text())
    assert all("\\" not in f["path"] for f in lock["files"])



def test_scan_writes_posix_paths(tmp_path):
    import pipelines.c_machine.download as cnc
    run = tmp_path / "M01" / "OP00" / "good" / "M01_Aug_2019_OP00_000.h5"
    run.parent.mkdir(parents=True)
    run.write_bytes(b"x")
    assert cnc.scan(tmp_path)[0]["path"] == "M01/OP00/good/M01_Aug_2019_OP00_000.h5"
    
    