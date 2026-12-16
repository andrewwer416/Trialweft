"""Read-only migrated project summary with untrusted historical labels."""

from trialweft.legacy_summary import render


def fixture():
    row = {"metric": "score", "value": 1, "run": "run-1", "seed": 0, "step": 0,
           "command": "private command", "branch": "cats", "commit": "a" * 40, "locator": "line-2",
           "issues": ["Check <code>"], "annotation": {"note": "owner & reviewer",
           "reference": {"source": "copy", "path": "notes.md"}}}
    file = {"id": "shared", "source": "box", "path": "scores.csv", "reviewer_note": "<script>alert(1)</script>",
            "issues": [], "observations": [row]}
    groups = {"cats": [file], "dogs": [{**file, "observations": [{**row, "branch": "dogs", "seed": None,
              "run": "", "command": "", "commit": ""}]}]}
    receipt = {"review_sha256": "a" * 64, "deferred": [{"file": "unknown-file"},
               {"file": "shared", "observation": "private-observation"}], "projects": {
                   name: {"path": f"trajectories/{name}", "dataset": "b" * 64,
                          "project_sha256": "c" * 64} for name in groups}}
    return receipt, groups


def test_separate_cards_count_one_shared_file_and_never_include_commands():
    receipt, groups = fixture()
    html = render(receipt, groups).decode()
    assert render(receipt, groups).decode() == html
    assert "<script" not in html and "default-src 'none'" in html
    assert "&lt;script&gt;" in html and "owner &amp; reviewer" in html and "copy / notes.md" in html
    assert "private command" not in html and "private-observation" not in html
    assert "1</b>Distinct assigned files" in html and "2</b>Assigned observations" in html
    assert "1 deferred observation and 1 deferred file" in html
    assert "Seed 0 · Step 0" in html and "1 missing seed" in html
    for path in ("migration.json", "library/index.html", "library/knowledge.html"):
        assert f'href="{path}"' in html
    for branch in ("cats", "dogs"):
        assert f"<h3>{branch}</h3>" in html and f"#node={branch}%3Aproject%3Aroot" in html


def test_limit_entries_and_include_reference_only_trajectory():
    receipt, groups = fixture()
    groups["cats"][0]["observations"] *= 1000
    groups["dogs"][0]["observations"] = []
    html = render(receipt, groups).decode()
    assert html.count("score = 1") == 6 and "994 more" in html
    assert "File reference" in html and "0 observations · 1 file reference" in html
    assert "1,000</b>Assigned observations" in html
