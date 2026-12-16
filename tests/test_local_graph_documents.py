import os

import pytest

from researchflow.hashing import DIGEST, sha
from trialweft import graph_documents
from trialweft.graph_documents import documents


def test_only_selected_documents_with_exact_citations(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    body = "# Calibration\r\nMeter response 0.12\r\n## Controls\nUse the same mirror.\n"
    (docs / "methods.md").write_bytes(body.encode())
    (tmp_path / "other.txt").write_text("unselected")
    assert documents("demo", tmp_path, []) == ([], [])
    nodes, edges = documents("demo", tmp_path, ["docs", "docs/methods.md"])
    assert (nodes, edges) == documents("demo", tmp_path, ["docs/methods.md", "docs"])
    for node in nodes:
        assert set(node) == {"id", "kind", "title", "source", "digest", "project", "text", "status"}
        assert node["id"].startswith("demo:" + node["kind"] + ":")
        assert node["project"] == "demo"
        assert DIGEST.fullmatch(node["digest"])
    doc, first, second = nodes
    assert doc["kind"] == "document"
    assert doc["digest"] == sha(body.encode())
    assert "Calibration" in first["title"] and "Controls" in second["title"]
    assert first["text"] + second["text"] == body
    assert first["source"] == "docs/methods.md:1-2"
    assert first["digest"] == sha(first["text"].encode())
    assert edges == [
        {"source": "demo:project:root", "relation": "contains", "target": doc["id"]},
        {"source": doc["id"], "relation": "contains", "target": first["id"]},
        {"source": doc["id"], "relation": "contains", "target": second["id"]},
    ]
    (docs / "methods.md").write_text(body + "New line.\n")
    changed = documents("demo", tmp_path, ["docs"])[0]
    assert doc["id"] != changed[0]["id"]
    assert first["digest"] == changed[1]["digest"]


def test_links_between_selected_files_are_data_only(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/readme.md").write_text(
        "[plot](../plot%20a.png#chart) [repeat](<../plot a.png>) [more](../other.txt) "
        "[external](https://example.org/plot%20a.png) [self](#intro) [local](/etc/passwd)"
    )
    (tmp_path / "plot a.png").write_bytes(b"image")
    (tmp_path / "other.txt").write_text("should never be read")
    nodes, edges = documents("demo", tmp_path, ["plot a.png", "docs"])
    doc, _, img = nodes
    assert img["kind"] == "artifact"
    assert img["status"] == "metadata_only" and img["digest"] == sha(b"image")
    assert [e for e in edges if e["relation"] == "references"] == [
        {"source": doc["id"], "relation": "references", "target": img["id"]}
    ]


@pytest.mark.parametrize("path", [".", "", "docs/.git/config", ".env", "secrets.txt",
                                  "configs/api_key.json", "docs/../../README", "/tmp/data",
                                  "keys/server.key", "docs\\private", "credentials.json"])
def test_reject_unsafe_paths(tmp_path, path):
    with pytest.raises(ValueError, match="relative"):
        documents("demo", tmp_path, [path])


def test_skip_hidden_links_and_secrets_in_directory(tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / ".git").mkdir()
    (folder / ".git/config").write_text("hidden")
    (folder / "visible.rst").write_text("Timing\n======\nContents")
    (folder / "id_rsa").write_text("hidden")
    (folder / "key.pem").write_text("hidden")
    (folder / "data.py").write_text('api_key = "hidden"')
    (folder / "params.json").write_text('{"password": "hidden"}')
    (folder / "info.txt").write_text("https://user:password@example.org/file")
    (folder / "service.txt").write_text("Authorization: Bearer abcdefghijklmn")
    (folder / "private").symlink_to(tmp_path)
    (folder / "copy").symlink_to(folder / "visible.rst")
    os.mkfifo(folder / "pipe")
    nodes, _ = documents("demo", tmp_path, ["notes"])
    assert len(nodes) == 2
    assert all(row["source"].startswith("notes/visible.rst") for row in nodes)
    for name in ("private/notes/visible.rst", "copy", "pipe", "data.py", "params.json", "info.txt", "service.txt"):
        with pytest.raises(ValueError):
            documents("demo", tmp_path, [f"notes/{name}"])


def test_long_json_line_preserves_full_citation(tmp_path):
    digest = sha(b"measured")
    payload = '{"data":"' + "x" * 4070 + '","version":"' + digest + '","comment":"' + "a" * 9500 + '"}'
    (tmp_path / "results.json").write_text(payload)
    nodes, _ = documents("demo", tmp_path, ["results.json"])
    chunks = nodes[1:]
    assert digest in chunks[1]["text"]
    assert "".join(item["text"] for item in chunks) == payload
    assert all(len(item["text"]) <= 8192 and len(item["title"]) < 160 for item in chunks)
    assert len({item["id"] for item in chunks}) == len(chunks)


def test_metadata_only_and_project_limits(tmp_path, monkeypatch):
    payload = b"abc" * 600000
    (tmp_path / "large.csv").write_bytes(payload)
    (tmp_path / "binary.txt").write_bytes(b"\xfe\xff")
    (tmp_path / "rows.csv").write_text("count,score\n2,12")
    nodes, _ = documents("demo", tmp_path, ["large.csv", "binary.txt", "rows.csv"])
    assert [n["kind"] for n in nodes] == ["artifact", "artifact", "document", "passage"]
    assert nodes[1]["digest"] == sha(payload)
    monkeypatch.setattr(graph_documents, "_MAX_TEXT", 1)
    with pytest.raises(ValueError, match="document text"):
        documents("demo", tmp_path, ["rows.csv"])


def test_moving_inventory_and_aliases(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/encoding.txt").write_text("\ufeffConsult the manual.")
    nodes, _ = documents("team", tmp_path, ["docs/"])
    assert nodes[-1]["text"] == "Consult the manual."
    with pytest.raises(ValueError, match="alias"):
        documents("team:other", tmp_path, ["docs"])

    original = graph_documents._transfer

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        (tmp_path / "docs/new.md").write_text("race")
        return result

    monkeypatch.setattr(graph_documents, "_transfer", change)
    with pytest.raises(ValueError, match="changed"):
        documents("team", tmp_path, ["docs"])
