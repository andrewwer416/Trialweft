"""Records recovered from private copies of inconsistent experiment files."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from trialweft import legacy_extract as legacy


def parse(tmp_path, suffix, content):
    path = tmp_path / "snapshot"
    path.write_text(content, encoding="utf-8")
    return legacy.extract(path, suffix=suffix)


@pytest.mark.parametrize("suffix,delimiter", [(".CSV", ","), (".tsv", "\t")])
def test_history_with_restarts_and_conflicts_retained(tmp_path, suffix, delimiter):
    commit = "a" * 40
    content = ("\ufeffrun_id,metric,value,step,seed,commit,command,branch\n"
               f"policy-1,reward,1.25,50,9,{commit},python train.py --seed 9,dogs\n"
               f"policy-1,reward,1.75,50,9,{commit},python train.py --seed 9,dogs\n"
               "policy-1,reward,-2,1,0,,,cats\n").replace(",", delimiter)
    first = parse(tmp_path, suffix, content)
    assert first == parse(tmp_path, suffix, content)
    assert not first["issues"]
    rows = first["observations"]
    assert rows[0] == {"run": "policy-1", "metric": "reward", "value": 1.25, "step": 50, "seed": 9,
                       "branch": "dogs", "commit": commit, "command": "python train.py --seed 9",
                       "locator": "line-2/measurement-1"}
    assert [r["value"] for r in rows] == [1.25, 1.75, -2]
    assert len({r["locator"] for r in rows}) == 3
    assert rows[-1]["seed"] == 0 and rows[-1]["branch"] == "cats"
    assert rows[-1]["commit"] == "" and rows[-1]["command"] == ""


def test_csv_malformed_and_missing_fields(tmp_path):
    out = parse(tmp_path, ".csv", 'run_id,reward,seed,step,commit\n1,2,3\n2,4,bad,1.4,aaaabcd\n,5,,,\n')
    assert len(out["issues"]) == 4
    a, b = out["observations"]
    assert a["run"] == "2" and a["step"] is None and a["seed"] is None and a["commit"] == "aaaabcd"
    assert b["run"] == "" and b["step"] is None and b["seed"] is None
    duplicate = parse(tmp_path, ".csv", "run,reward,Reward\n1,1,2\n")
    assert not duplicate["observations"] and duplicate["issues"]


@pytest.mark.parametrize("suffix", [".jsonl", ".ndjson"])
def test_jsonl_handles_partial_lines_and_nested_custom_metrics(tmp_path, suffix):
    result = parse(tmp_path, suffix, '{"run_id":"dog","metrics":{"f1":0.5,"custom/coverage":1.25e-2}}\n'
                                     '{"reward":2,"reward":4}\n'
                                     '{"run":"cat","metric":"ndvi","value":0.2}\n'
                                     '{"unclosed":\n')
    a, b, c = result["observations"]
    assert a["metric"] == "f1" and b["metric"] == "custom/coverage" and b["value"] == .0125
    assert c["metric"] == "ndvi" and c["run"] == "cat" and c["locator"].startswith("line-3/")
    assert len(result["issues"]) == 2


@pytest.mark.parametrize("envelope", ["list", "object", "records"])
def test_json_explicit_values_only(tmp_path, envelope):
    row = {"run_id": 85, "config": {"accuracy": .25}, "epoch": 12, "iteration": 4,
           "eval/recall@20": 0, "train_loss": "3.7e-5", "timestamp": 2}
    source = {"list": [row], "object": row, "records": {"records": [row]}}[envelope]
    result = parse(tmp_path, ".json", json.dumps(source))
    assert not result["issues"]
    rows = result["observations"]
    assert [(r["metric"], r["value"]) for r in rows] == [("eval/recall@20", 0), ("train_loss", .000037)]
    assert all(r["step"] is None and r["run"] == "85" for r in rows)


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "true", "null", "1e999", "-1e-999", '"1 kg"', '"1_000"'])
def test_not_finite_or_not_a_number(tmp_path, raw):
    result = parse(tmp_path, ".json", '{"reward":' + raw + '}')
    assert not result["observations"] and result["issues"]


def test_log_metadata_does_not_leak_to_neighbors(tmp_path):
    result = parse(tmp_path, ".log", "run_id=bad step=80\n"
                                    "INFO run_id=orbit-07 reward=0.5 step=1 seed=7\n"
                                    "reward: -0.3\n"
                                    "reward=1 reward=2\n"
                                    "INFO loss=0.71 seed=3\n")
    a, b, c = result["observations"]
    assert a["step"] == 1 and a["seed"] == 7 and a["run"] == "orbit-07"
    assert b["run"] == "" and b["step"] is None and b["seed"] is None
    assert c["metric"] == "loss" and c["seed"] == 3
    assert result["issues"]
    numbers = parse(tmp_path, ".txt", "1.4\n0.5\n1\n")
    assert numbers["issues"] and not numbers["observations"]


@pytest.mark.parametrize("command", ["python train.py --api-key sample-value", "env DB_PASSWORD=sample-value",
                                     "python train.py https://host/?value=sample-value", "python -p sample-value",
                                     "train --token sample-value", "A=sample-value train", "run\nsample-value"])
def test_diagnostics_and_fields_never_echo_detected_secrets(tmp_path, command):
    result = parse(tmp_path, ".json", json.dumps({"run": "token-sample-value", "reward": 2.1,
                                                 "command": command, "branch": "secret-sample-value",
                                                 "metrics": {"private-key-sample-value": 5}}))
    row, = result["observations"]
    assert row["command"] == row["run"] == row["branch"] == ""
    assert result["issues"] and "sample-value" not in json.dumps(result)


def test_sqlite_readonly_skip_queries_views_and_generated_columns(tmp_path):
    path = tmp_path / "snapshot ?#"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE scores (run_id TEXT, step INTEGER, reward REAL, secret TEXT)")
        db.execute("INSERT INTO scores VALUES ('r1',1,2.0,'sample-value')")
        db.execute("INSERT INTO scores VALUES ('r1',1,2.5,'sample-value')")
        db.execute("CREATE TABLE metrics (run_uuid TEXT, key TEXT, value REAL, is_nan INTEGER)")
        db.execute("INSERT INTO metrics VALUES ('r2','ndvi',0.1,0)")
        db.execute("INSERT INTO metrics VALUES ('r2','score',0,1)")
        db.execute("CREATE VIEW old AS SELECT * FROM scores")
        db.execute("CREATE TABLE scratch (i INT, reward REAL GENERATED ALWAYS AS (i+5))")
        db.execute("INSERT INTO scratch(i) VALUES (10)")
        db.execute('CREATE TABLE "unsafe;name" (reward REAL)')
        db.execute('INSERT INTO "unsafe;name" VALUES (3)')
    before = path.read_bytes()
    path.chmod(0o400)
    out = legacy.extract(path, suffix=".sqlite3")
    assert [r["value"] for r in out["observations"]] == [0.1, 2.0, 2.5]
    assert out["observations"][0]["run"] == "r2"
    assert out["observations"][1]["locator"].startswith("table-scores/row-1/")
    assert len(out["issues"]) == 3
    assert path.read_bytes() == before and set(tmp_path.iterdir()) == {path}
    assert "sample-value" not in json.dumps(out)


def test_sqlite_reject_wal_header_and_sidecars(tmp_path):
    path = tmp_path / "snapshot"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE events (reward REAL)")
        db.execute("INSERT INTO events VALUES (3)")
    sidecar = Path(str(path) + "-journal")
    sidecar.touch()
    out = legacy.extract(path, suffix=".db")
    assert not out["observations"] and out["issues"]
    sidecar.unlink()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
    assert not Path(str(path)+"-wal").exists()
    out = legacy.extract(path, suffix=".sqlite")
    assert not out["observations"] and out["issues"]


@pytest.mark.parametrize("suffix", [".csv", ".json", ".sqlite", ".pickle"])
def test_no_follow_or_unhandled_binary(tmp_path, suffix):
    path = tmp_path / "source"
    path.write_bytes(b"\xff\x00")
    copy = tmp_path / "copy"
    copy.symlink_to(path)
    for item in (path, copy):
        out = legacy.extract(item, suffix=suffix)
        assert not out["observations"] and out["issues"]
        assert str(item) not in json.dumps(out)


def test_observation_and_issue_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(legacy, "_MAX_OBSERVATIONS", 2)
    out = parse(tmp_path, ".jsonl", '{"reward":1}\n' * 3)
    assert len(out["observations"]) == 2 and "partial" in out["issues"][-1]
    out = parse(tmp_path, ".jsonl", 'bad\n' * 2000)
    assert len(out["issues"]) == 100
    monkeypatch.setattr(legacy, "_MAX_TEXT", 3)
    out = parse(tmp_path, ".txt", "reward=2")
    assert not out["observations"] and out["issues"]
