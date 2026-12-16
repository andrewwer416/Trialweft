import hashlib
import json
from pathlib import Path

import pytest

from trialweft.cli import main
from trialweft.demo import demo
from trialweft.library import refresh


def test_refresh_private_library_and_changes(tmp_path, capsys):
    demo(tmp_path / "demo")
    notes = tmp_path / "notes.md"
    notes.write_text("# Older results\nOld study")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": "trialweft.catalog.v1", "projects": {
        "study": {"path": "demo"}, "docs": {"type": "documents", "path": ".", "documents": ["notes.md"]}}}))
    out = tmp_path / "first"
    assert main(["graph", "refresh", str(catalog), str(out)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert hashlib.sha256((out / "receipt.json").read_bytes()).hexdigest() == data["receipt_sha256"]
    assert data["summary"]["studies"] == 1 and "changes.json" not in data["files"]
    assert Path(data["index"]).read_text().count("knowledge.html#node=") == 3
    assert out.stat().st_mode & 0o077 == 0
    previous = out / "knowledge.json"
    with pytest.raises(ValueError, match="digest"):
        refresh(catalog, tmp_path / "bad", previous=previous, expected="0" * 64)
    with pytest.raises(ValueError, match="aliases"):
        refresh(catalog, tmp_path / "bad", previous=previous, projects=["study"])
    assert not (tmp_path / "bad").exists()
    notes.write_text("# Follow-up\nChanged")
    second = refresh(catalog, tmp_path / "second", previous=previous, expected=data["graph_sha256"])
    assert second["graph_sha256"] != data["graph_sha256"]
    assert "changes.json" in second["files"]
    assert json.loads((tmp_path / "second/changes.json").read_text())["removed"]
    with pytest.raises(ValueError):
        refresh(catalog, out)
    for name, digest in data["files"].items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest


def test_failed_refresh_cleans_stage(tmp_path, monkeypatch):
    demo(tmp_path / "demo")
    spec = tmp_path / "catalog.json"
    spec.write_text('{"schema_version":"trialweft.catalog.v1","projects":{"a":{"path":"demo"}}}')
    names = set(tmp_path.iterdir())
    def fail(graph):
        raise ValueError("Rendering failed")
    monkeypatch.setattr("trialweft.library.render", fail)
    with pytest.raises(ValueError, match="Rendering"):
        refresh(spec, tmp_path / "library")
    assert set(tmp_path.iterdir()) == names
