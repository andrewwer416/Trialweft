"""Commands and dependencies are review leads only. All inputs are synthetic."""

from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from trialweft.legacy_links import analyze


def inspect(contents, rows=None):
    files = []
    for key, data in contents.items():
        source, path = key.split("/", 1)
        files.append({"id": key, "source": source, "path": path, "size": len(data),
                      "digest": sha256(data).hexdigest(), "observations": (rows or {}).get(key, [])})
    return analyze(files, lambda f: contents[f["id"]])


def word_document(parts, extra=""):
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + extra +
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body><w:p><w:r><w:t>Notes</w:t></w:r></w:p><w:p>' +
           "".join(f"<w:r><w:t>{part}</w:t></w:r>" for part in parts) +
           '</w:p></w:body></w:document>')
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
        archive.writestr("word/comments.xml", "python ignored.py")
    return buffer.getvalue()


def test_docx_multiple_runs_and_ambiguous_origins():
    result = inspect({
        "archive/notes.docx": word_document(["python tra", 'in.py --config "opt 2.yaml" --label-map=map.csv']),
        "other/train.py": b"raise RuntimeError",
        "archive/train.py": b"",
        "inputs/map.csv": b"a,b\n0,cat",
    })
    note = result["archive/notes.docx"]
    assert note["role"] == "commands"
    assert note["commands"] == [{"text": 'python train.py --config "opt 2.yaml" --label-map=map.csv',
                                  "locator": "paragraph 2"}]
    assert note["links"] == [
        {"path": "train.py", "role": "code", "candidates": ["archive/train.py", "other/train.py"]},
        {"path": "opt 2.yaml", "role": "parameters", "candidates": []},
        {"path": "map.csv", "role": "labels", "candidates": ["inputs/map.csv"]},
    ]
    assert result["inputs/map.csv"]["role"] == "labels"


@pytest.mark.parametrize("document", [
    b"python train.py",
    word_document(["python &entry;"], '<!DOCTYPE x [<!ENTITY entry "train.py">]>'),
    word_document(["python train.py", " " * 1300000]),
])
def test_skip_bad_or_oversized_document(document):
    item = inspect({"a/start.docx": document})["a/start.docx"]
    assert not item["commands"] and not item["links"]
    assert "Could not safely inspect this format" in item["reasons"]


def test_static_script_dependencies_do_not_execute_or_evaluate_paths(tmp_path):
    marker = tmp_path / "never-created"
    script = f"""
from helper import launch
import pandas as pd
open({str(marker)!r}, "w")
labels = pd.read_csv('inputs/label_map.csv')
f = open('sweep.yaml')
images = np.load('images.npy')
open('private.csv', mode='w')
pd.read_csv(compute_name())
"""
    result = inspect({
        "lab/pipeline.py": script.encode(),
        "lab/helper.py": b"",
        "lab/inputs/label_map.csv": b"id,name\n0,ocean",
        "batch/sweep.yaml": b"learning_rate: 0.1",
    })
    assert not marker.exists()
    assert result["lab/pipeline.py"]["role"] == "code"
    links = result["lab/pipeline.py"]["links"]
    assert {link["path"]: link["role"] for link in links} == {
        "helper.py": "code", "inputs/label_map.csv": "labels", "sweep.yaml": "parameters", "images.npy": "data"}
    assert result["batch/sweep.yaml"]["role"] == "parameters"
    assert result["lab/inputs/label_map.csv"]["role"] == "labels"


def test_csv_yaml_and_command_roles():
    reports = inspect({
        "lab/grid.csv": b"seed,batch_size,epochs",
        "lab/unknown.yml": b"optimizer: sgd",
        "lab/other.csv": b"class_id,class_name",
        "lab/params.tsv": b"a\tb",
        "lab/a.csv": b"z,x",
        "lab/report.csv": b"accuracy,seed",
        "lab/scores.csv": b"command,metric,value",
        "lab/x.yaml": b"classes: [dogs,cats]",
    }, {"lab/scores.csv": [{"command": "python -m app.run --data a.csv", "locator": "line 2"}],
        "lab/report.csv": [{"command": "", "locator": "line 2"}]})
    assert [r["role"] for r in reports.values()] == [
        "parameters", "parameters", "labels", "parameters", "data", "results", "results", "labels"]
    assert reports["lab/scores.csv"]["links"][0]["path"] == "app/run.py"


def test_suspicious_commands_skipped_and_limits():
    lines = ["leading text python ignored.py", "python train.py --api-key private",
             "python train.py --data=/root/input.csv", "python ../unsafe.py",
             "python train.py && echo no", "python train.py --config $PATH", "python train.py | cat",
             "python -c 'pass'", "bash run.sh > out.log", "python train.py --data https://example.com",
             "python train.py --password=123", 'python train.py --key value', "python train.py --config 'missing",
             "$ python ok.py --config good.yml", "`python ok.py --config good.yml`",
             "Command: bash start.sh --data table.csv"]
    result = inspect({"lab/launch.md": "\n".join(lines).encode(),
                      "lab/many.txt": "\n".join(f"python {i}.py --config {i}.yaml --data x{i}.csv"
                                               for i in range(100)).encode()})
    note = result["lab/launch.md"]
    assert note["commands"] == [{"text": "python ok.py --config good.yml", "locator": "line 14"},
                                 {"text": "bash start.sh --data table.csv", "locator": "line 16"}]
    assert len(result["lab/many.txt"]["commands"]) == 16
    assert len(result["lab/many.txt"]["links"]) == 32


def test_unreadable_files_skipped_and_callback_failures_propagate():
    big = {"id": "large", "source": "desk", "path": "train.py", "size": 3 * 1024 * 1024,
           "digest": "a" * 64, "observations": []}
    def fail(_):
        raise ValueError("failed verification")
    assert not analyze([big, dict(big, id="none", digest="", size=None)], fail)["large"]["commands"]
    with pytest.raises(ValueError, match="failed verification"):
        analyze([dict(big, size=1)], fail)


def test_conflicting_roles_remain_unknown():
    result = inspect({"desk/score.csv": b"score,batch_size",
                      "desk/run.txt": b"python estimate.py --params-file score.csv",
                      "desk/other.md": b"python plot.py --results score.csv"},
                     {"desk/score.csv": [{"command": "", "locator": "line 2"}]})
    assert result["desk/score.csv"]["role"] == "unknown"
    assert "Conflicting role clues" in result["desk/score.csv"]["reasons"]


def test_keyword_literal_and_assignment_target_and_scan_limit():
    result = inspect({"desk/load.py": b"labels = pd.read_csv(filepath_or_buffer='a.csv')",
                      "desk/a.csv": b"0,cat",
                      "desk/notes.txt": b"\n" * 20000 + b"python estimate.py"})
    assert result["desk/a.csv"]["role"] == "labels"
    assert result["desk/notes.txt"]["commands"] == []
    assert "Command scan limit reached" in result["desk/notes.txt"]["reasons"]
