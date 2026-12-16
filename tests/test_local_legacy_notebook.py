"""Stored notebook outputs and recorded entry-point hashes provide separate evidence."""

import json
from pathlib import Path

from trialweft import KnowledgeGraph, legacy
from trialweft.legacy_notebook import extract
from researchflow.hashing import canonical, sha


def stream(text):
    return {"output_type":"stream", "name":"stdout", "text": text}


def notebook(cells):
    return canonical({"nbformat":4,"nbformat_minor":5,"metadata":{},"cells":cells})


def cell(source, count, *items):
    return {"cell_type":"code","execution_count":count,"source":source,"outputs":list(items)}


def test_notebook_and_code_are_separate(tmp_path):
    src = tmp_path / "lab"
    src.mkdir()
    code = "print('reward=999')\n"
    (src/"old.py").write_text(code)
    (src/"log.ipynb").write_bytes(notebook([
        {"cell_type":"markdown","source":"run_id=fake reward=555"},
        cell([code],5,stream(["run_id=trial-1 reward=0.75\n","this is unrelated text"])),
        cell("reward=444",4,{"output_type":"execute_result","execution_count":7,
                            "data":{"text/html":"reward=111","text/plain":"run=trial-2 reward=0.9"}}),
        cell("",4,stream('{"run_id":"trial-3","metrics":{"accuracy":0.72}}\n')),
        cell("",None,stream("reward=2.5"),{"output_type":"display_data","data":{"text/html":"reward=101"}}),
        cell("",None,{"output_type":"error","traceback":["reward=666"]}),
    ]))
    legacy.discover(src,"lab",tmp_path/"catalog")
    bundle=tmp_path/"capture"
    legacy.collect(tmp_path/"catalog",bundle,code=True)
    assert legacy.review([bundle],tmp_path/"default")["observations"]==0
    review=tmp_path/"review"
    pin=legacy.review([bundle],review,notebooks=True)
    assert pin["observations"]==4
    doc=json.loads((review/"review.json").read_bytes())
    f,=[f for f in doc["files"] if f["path"]=="log.ipynb"]
    issues=" ".join(f["issues"])
    for phrase in ("Repeated execution", "counts out of order", "counts disagree","no usable execution", "hidden state"):
        assert phrase in issues
    assert [r["value"] for r in f["observations"]]==[0.75,0.9,0.72,2.5]
    first=f["observations"][0]
    digest=sha(code.encode())
    assert first["notebook"]=={"execution_count":5,"saved_source_sha256":digest}
    assert first["reconstruction"]["candidates"]=={digest:["same bytes as saved notebook cell"]}
    assert first["locator"]=="cell-2/output-1/line-1/measurement-1"
    assert not first["commit"] and not first["command"]
    for secret in [b"reward=555",b"reward=999",b"reward=666",b"reward=111",b"unrelated text"]:
        assert secret not in (review/"review.html").read_bytes()
    choices=json.loads((review/"assignments.json").read_bytes())
    choices["files"][0]["trajectory"]="old"
    (tmp_path/"choices").write_bytes(canonical(choices))
    legacy.apply(review,tmp_path/"choices",tmp_path/"result",expected=pin["sha256"])
    graph=KnowledgeGraph.load(tmp_path/"result/library/knowledge.json")
    assert graph.search("notebook",kind="legacy_observation")["hits"][0]["status"]=="historical_unverified"


def test_unusable_notebook_outputs(tmp_path):
    path=tmp_path/"log.ipynb"
    for content in [b"not JSON", b'{"nbformat":3,"cells":[]}',notebook([None]*2001),
                    notebook([cell("",0,stream("password=secret reward=123"),None,stream([4,5]))])]:
        path.write_bytes(content)
        data=extract(path)
        assert not data["observations"] and data["issues"]
        assert b"secret" not in canonical(data)


def test_log_reports_an_exact_hash_for_a_renamed_script(tmp_path):
    src=tmp_path/"job"
    src.mkdir()
    digest=sha(b"saved script bytes")
    (src/"renamed.py").write_bytes(b"saved script bytes")
    (src/"old.log").write_text(f"run_id=sim-77 reward=0.44 script_sha256={digest.upper()}\n"
        +"run_id=sim-78 reward=0.43 entrypoint_sha256="+"a"*64+"\n"
        +"run_id=sim-79 reward=0.45 script_sha256=invalid\n")
    legacy.discover(src,"job",tmp_path/"catalog")
    legacy.collect(tmp_path/"catalog",tmp_path/"capture",code=True)
    legacy.review([tmp_path/"capture"],tmp_path/"review")
    r=json.loads((tmp_path/"review/review.json").read_bytes())
    first,second,third=r["files"][0]["observations"]
    assert first["reconstruction"]["candidates"]=={digest:["exact reported script SHA-256"]}
    assert first["script_sha256"]==digest and first["commit"]==""
    assert not second["reconstruction"]["candidates"]
    assert "reported script hash absent from inspected bytes" in second["reconstruction"]["issues"]
    assert "script_sha256" not in third
