import json
from http.client import HTTPConnection
from threading import Thread

import pytest

from trialweft import Project
from trialweft.cli import main
from trialweft.report import render, server


@pytest.fixture
def command(capsys):
    def call(*args, fail=False):
        code = main([str(a) for a in args])
        out, error = capsys.readouterr()
        if fail:
            assert code == 2 and not out and error.startswith("Trialweft:")
            return error
        assert code == 0, error
        return json.loads(out)
    return call


def test_cli_demo_recovery_and_report(command, tmp_path):
    work = tmp_path / "study"
    result = command("demo", work)
    assert result["dataset_versions"] == 2 and result["runs"] == 8 and result["disposition"] == "retain"
    command("demo", work, fail=True)
    project = ["--project", work]
    assert command(*project, "study", "compare", result["plan_id"])["mean_delta"] == -0.25
    report = tmp_path / "summary.html"
    command(*project, "report", report)
    assert "Paired results" in report.read_text() and "Retain baseline" in report.read_text()
    command(*project, "report", report, fail=True)
    copy = tmp_path / "review"
    receipt = command(*project, "handoff", copy)
    work.rename(tmp_path / "unavailable")
    assert command("--project", copy, "verify", receipt["sha256"]) == receipt
    restore = tmp_path / "rankings"
    command("--project", copy, "dataset", "restore", result["dataset_diff"]["left"], restore)
    assert len(json.loads((restore / "rankings.json").read_text())) == 3


def test_cli_manual_flow_and_frozen_seeds(tmp_path, command):
    path = tmp_path / "project"
    command("init", path, "--name", "Experiment")
    command("init", path, fail=True)
    source = tmp_path / "samples"
    source.write_text("a")
    project = ["--project", path]
    data = command(*project, "dataset", "save", "samples", source)
    study = [*project, "study"]
    plan = command(*study, "plan", "Faster?", "--input", "eval=" + data["id"],
                   "--metric", "latency", "--direction", "minimize", "--seed", 1, "--seed", 2, "--max", "loss=2")
    pid = plan["id"]
    obs = [*study, "observe", pid]
    for value in ("nan", "inf", "3e500"):
        command(*obs, "baseline", "--seed", 1, "--metric", "latency=" + value, fail=True)
    command(*obs, "baseline", "--seed", 5, "--metric", "latency=1", fail=True)
    assert command(*study, "runs", pid) == []
    for seed in (1, 2):
        command(*obs, "baseline", "--seed", seed, "--metric", "latency=20")
        command(*obs, "candidate", "--seed", seed, "--metric", "latency=15", "--metric", "loss=2")
        command(*obs, "candidate", "--seed", seed, "--metric", "latency=22", fail=True)
        assert command(*study, "compare", pid)["met"] == (seed == 2)
    args = [*project, "decision", "record", pid]
    decision = command(*args, "advance", "--rationale", "Meets both conditions")
    command(*args, "hold", "--rationale", "Needs replication", "--supersedes", decision["id"])
    assert {r["status"] for r in command(*project, "decision", "queue")} == {"hold", "superseded"}


def test_missing_required_constraint(tmp_path):
    project = Project.init(tmp_path)
    file = tmp_path / "fixture"
    file.write_text("sample")
    data = project.datasets.save("data", file)
    options = dict(inputs={"test": data["id"]}, metric="quality", candidate_limits={"cost": 4})
    with pytest.raises(ValueError):
        project.experiments.plan("Query", seeds=[1, 1], **options)
    pid = project.experiments.plan("Query", **options)["id"]
    for arm, score in (("baseline", 1), ("candidate", 2)):
        with project.experiments.run(pid, arm, seed=1) as run:
            run.log_metric("quality", score)
    result = project.decisions.compare(pid)
    assert not result["met"] and "cost" in result["blockers"][0]


def test_report_escapes_text_and_only_serves_the_root(tmp_path):
    project = Project.init(tmp_path, name="<script>foo</script>")
    assert b"<script>" not in render(project)
    with server(project, 0) as http:
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            for path, host, status in [("/", "other.example", 421), ("/.trialweft/project.json", None, 404),
                                       ("/", None, 200)]:
                connection = HTTPConnection(*http.server_address, timeout=3)
                connection.request("GET", path, headers={"Host": host} if host else {})
                resp = connection.getresponse()
                body = resp.read()
                connection.close()
                assert resp.status == status
                if status == 200:
                    assert b"&lt;script&gt;" in body and "frame-ancestors 'none'" in resp.getheader("Content-Security-Policy")
        finally:
            http.shutdown()
            worker.join(timeout=3)


def test_existing_gitlab_offline(command):
    info = command("doctor", "--gitlab-url", "https://git.example.invalid:8443/tools/gitlab/")
    assert info["gitlab"]["api"] == "https://git.example.invalid:8443/tools/gitlab/api/v4"
    assert not info["gitlab"]["network_checked"]
    for url in ("http://git.invalid", "https://git.invalid:99999", "https://git.invalid/api/v4",
                "https://user:password@git.invalid", "https://git.invalid/a/../b", "https://git.invalid?key=value"):
        command("doctor", "--gitlab-url", url, fail=True)
