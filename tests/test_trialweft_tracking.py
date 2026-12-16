"""Focused snapshot validation and a read-only import from isolated, real MLflow."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import re
from types import SimpleNamespace

import pytest

from researchflow.hashing import canonical, sha
from researchflow.models import EVIDENCE_SCHEMA, Snapshot, metric_observation
from trialweft import Project
from trialweft import tracking
from trialweft.handoff import handoff, verify


def setup_study(tmp_path):
    project = Project.init(tmp_path / "project")
    source = tmp_path / "scenarios.csv"
    source.write_bytes(b"case\n1\n")
    dataset = project.datasets.save("scenarios", source)
    plan = project.experiments.plan("Reduce jitter?", inputs={"test": dataset["id"]}, seeds=[11, 22],
                                    metric="jitter", direction="minimize", candidate_limits={"cost": 12})
    return project, plan["id"]


def parameters():
    return {"seed": "11", "protocol_revision": "1" * 64, "evaluation_id": "2" * 64,
            "input_manifest_id": "3" * 64, "metric_direction": "lower", "metric_version": "1",
            "metric_units": "degrees"}


@pytest.fixture
def offline(tmp_path, monkeypatch):
    project, plan_id = setup_study(tmp_path)
    raw = b"evidence"
    payload = {"schema_version": EVIDENCE_SCHEMA,
               "source": {"tracking_instance_id": "lab", "experiment_id": "1", "run_id": "a" * 32},
               "run_url": "https://example.invalid/lab", "params": parameters(), "tags": {},
               "mlflow_client_version": "3.11.1", "execution_status": "FINISHED",
               "start_ms": 1, "end_ms": 2, "parent_run_id": None, "child_run_ids": [],
               "code": {"sha": "f" * 40, "authority": "run_assertion"}, "inputs": [],
               "metrics": {name: metric_observation([{"step": 0, "time_ms": 1, "invalid": None,
                                                      "value": value}], None)
                           for name, value in (("jitter", 0.4), ("cost", 8))},
               "artifacts": [{"path": "nested/result.txt", "sha256": sha(raw), "size": len(raw),
                              "state": "retained"}], "verification": "unverified", "evidence_state": "recorded",
               "gaps": [], "complete": True}

    def capture(path, run_id, plan, arm, store):
        store.put(raw)
        config = SimpleNamespace(uri="https://example.invalid", alias="lab", experiment_ids=("1",),
                                 experiment_names=(), artifacts=("nested/result.txt",),
                                 metrics=[SimpleNamespace(name=name, fixed_step=None)
                                          for name in ("jitter", "cost")])
        return config, Snapshot.seal(payload, store)

    def ingest(arm="candidate", seed=11):
        return tracking.import_run(project, plan_id, arm, seed=seed, tracking_config=tmp_path / "tracking.json",
                                   run_id=payload["source"]["run_id"])

    monkeypatch.setattr(tracking, "_capture", capture)
    return project, payload, ingest


@pytest.mark.parametrize("damage", ["snapshot", "artifact", "manifest"])
def test_missing_or_corrupt_import_invalidates_review_and_handoff(offline, tmp_path, damage, monkeypatch):
    from trialweft.graph_records import records

    project, data, ingest = offline
    for seed in (11, 22):
        for arm in ("baseline", "candidate"):
            data["params"].update(seed=str(seed), arm=arm)
            data["source"]["run_id"] = f"{arm == 'candidate':01d}{seed:031d}"
            score = 0.8 if arm == "baseline" else 0.4
            data["metrics"]["jitter"] = metric_observation(
                [{"step": 0, "time_ms": 1, "invalid": None, "value": score}], None)
            receipt = ingest(arm, seed)
    monkeypatch.setattr(tracking, "_capture", lambda *_: pytest.fail("Unexpected MLflow read"))
    pid = receipt["plan_id"]
    original = project.decisions.record(pid, disposition="advance", rationale="Paired margin exceeded")
    assert project.decisions.queue()[0]["status"] == "current"
    target = tmp_path / "valid"
    digest = handoff(project, target)["sha256"]
    assert verify(Project(target), digest)["verified"]
    root = project.root / "datasets"
    if damage == "snapshot":
        (root / "objects" / receipt["snapshot_sha256"]).write_bytes(b"modified")
    elif damage == "artifact":
        (root / "objects" / sha(b"evidence")).unlink()
    else:
        (root / "versions" / receipt["tracking_snapshot_dataset_id"]).unlink()
    report = project.decisions.compare(pid)
    assert not report["met"] and report["mean_delta"] is None
    decision, = project.decisions.queue()
    assert decision["stale"] and "MLflow" in " ".join(decision["reasons"])
    assert project.decisions.get(original["id"]) == original
    with pytest.raises(ValueError, match="Cannot advance"):
        project.decisions.record(pid, disposition="advance", rationale="Retry", supersedes=original["id"])
    with pytest.raises(ValueError, match="MLflow"):
        handoff(project, tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()
    with pytest.raises(ValueError, match="MLflow"):
        verify(project, digest)
    with pytest.raises(ValueError, match="MLflow"):
        records("lab", project)


@pytest.mark.parametrize("field", ["seed", "plan", "arm", "metric", "missing_cost", "source", "code",
                                   "missing_snapshot", "bad_snapshot", "inventory", "rules"])
def test_valid_record_digests_cannot_hide_inconsistent_tracking_binding(offline, tmp_path, field):
    project, _, ingest = offline
    receipt = ingest()
    imported = project.experiments.get_run(receipt["run_id"])
    plan_id = imported["plan_id"]
    params, external, metrics = imported["parameters"], imported["mlflow"], imported["metrics"]
    if field == "plan":
        plan_id = project.experiments.plan("Different plan?", metric="jitter", direction="minimize",
                                          inputs=project.experiments.get_plan(plan_id)["inputs"])["id"]
    elif field == "metric":
        metrics["jitter"] = 0.1
    elif field == "missing_cost":
        del metrics["cost"]
    elif field == "source":
        external["experiment_id"] = "5"
    elif field == "code":
        params["asserted_code_sha"] = "c" * 40
    elif field == "missing_snapshot":
        del params["tracking_snapshot_dataset_id"]
    elif field in ("bad_snapshot", "inventory", "rules"):
        directory = tmp_path / "replacement"
        version = params["tracking_snapshot_dataset_id"]
        project.datasets.restore(version, directory)
        metadata = project.datasets.get(version)["metadata"]
        if field == "bad_snapshot":
            (directory / "snapshot.json").write_bytes(b"{}")
            metadata["snapshot_sha256"] = params["snapshot_sha256"] = sha(b"{}")
        elif field == "inventory":
            (directory / "artifacts/nested/result.txt").write_bytes(b"changed")
        else:
            metadata["rules"]["jitter"] = {"kind": "fixed_step", "step": 0}
        params["tracking_snapshot_dataset_id"] = project.datasets.save(
            tracking.DATASET, directory, metadata=metadata)["id"]
    with project.experiments.run(plan_id, "baseline" if field == "arm" else "candidate",
                                 seed=22 if field == "seed" else 11, parameters=params) as run:
        run.bind_mlflow(**external)
        for name, value in metrics.items():
            run.log_metric(name, value)
    plan = project.experiments.get_plan(plan_id)
    with pytest.raises(ValueError, match="MLflow evidence verification failed"):
        tracking.verify_imports(project.datasets, {plan_id: plan}, [project.experiments.get_run(run.id)])
    assert any("MLflow evidence verification" in s for s in project.decisions.compare(plan_id)["blockers"])
    with pytest.raises(ValueError, match="MLflow evidence verification failed"):
        handoff(project, tmp_path / "invalid")


def test_concurrent_retry_and_change(offline):
    project, payload, ingest = offline
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: ingest(), range(2)))
    assert sorted(r["reused"] for r in results) == [False, True]
    assert results[0]["run_id"] == results[1]["run_id"]
    with pytest.raises(ValueError, match="already bound"):
        ingest("baseline")
    payload["end_ms"] += 1
    with pytest.raises(ValueError, match="changed"):
        ingest()
    payload["source"]["run_id"] = "b" * 32
    payload["params"]["evaluation_id"] = "c" * 64
    with pytest.raises(ValueError, match="Incompatible"):
        ingest("baseline")
    assert project.status()["runs"] == 1 and project.status()["dataset_versions"] == 2


@pytest.mark.parametrize("kind", ["status", "scope", "arm", "seed", "direction", "constraint", "artifact", "gap"])
def test_ineligible_snapshots_leave_no_local_attempt(offline, kind):
    project, data, ingest = offline
    if kind == "status":
        data["execution_status"] = "KILLED"
    elif kind == "scope":
        data["source"]["experiment_id"] = "2"
    elif kind in {"arm", "seed", "direction"}:
        data["params"][{"direction": "metric_direction"}.get(kind, kind)] = "baseline"
    elif kind == "constraint":
        del data["metrics"]["cost"]
    elif kind == "artifact":
        data["artifacts"] = []
    else:
        data.update(complete=False, gaps=["missing budget"])
    with pytest.raises(ValueError):
        ingest()
    assert project.status()["runs"] == 0 and project.status()["dataset_versions"] == 1


@pytest.fixture(scope="session")
def out(tmp_path_factory):
    return tmp_path_factory.mktemp("receipts")


@pytest.fixture(scope="session")
def tracking_server(tmp_path_factory, out):
    import os
    from pathlib import Path
    import signal
    import socket
    import subprocess
    import sys
    import time
    import requests

    workspace = tmp_path_factory.mktemp("tracking")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    uri = f"http://127.0.0.1:{port}"
    command = [str(Path(sys.executable).with_name("mlflow")), "server", "--host", "127.0.0.1",
               "--port", str(port), "--workers", "1", "--backend-store-uri",
               "sqlite:///tracking.sqlite", "--serve-artifacts", "--artifacts-destination",
               "./artifacts", "--uvicorn-opts", "--access-log"]
    with (out / "mlflow-server.log").open("wb") as logfile:
        process = subprocess.Popen(command, cwd=workspace, stdout=logfile,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            # A cold MLflow schema migration can take more than 20 seconds on a shared runner.
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    pytest.fail("MLflow server exited before readiness")
                try:
                    health = requests.get(uri + "/health", timeout=0.25)
                    if health.ok:
                        break
                except requests.RequestException:
                    pass
                time.sleep(0.2)
            else:
                pytest.fail("MLflow server did not start")
            yield uri, workspace
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)


def test_loopback_read_only_and_handoff(tracking_server, tmp_path, out):
    from mlflow import MlflowClient

    uri, _ = tracking_server
    project, plan_id = setup_study(tmp_path)
    client = MlflowClient(tracking_uri=uri)
    experiment = client.create_experiment("trialweft-import")
    ids = {}
    artifact = tmp_path / "report.txt"
    artifact.write_bytes(b"synthetic\n")
    for arm, score in (("baseline", 0.8), ("candidate", 0.5)):
        run_id = client.create_run(experiment, tags={"mlflow.source.git.commit": "f" * 40}).info.run_id
        ids[arm] = run_id
        for key, value in {**parameters(), "arm": arm, "api_key": "do-not-retain"}.items():
            client.log_param(run_id, key, value)
        client.log_metric(run_id, "jitter", score, step=0)
        client.log_metric(run_id, "jitter", score + 1, step=1)
        client.log_metric(run_id, "cost", 11)
        client.log_artifact(run_id, str(artifact), "results")
        client.set_terminated(run_id, "FINISHED")

    parser = argparse.ArgumentParser()
    parser.add_argument("--project")
    tracking.register(parser.add_subparsers(dest="command", required=True))
    config = tmp_path / "tracking.json"
    settings = {"schema_version": "researchflow.tracking.v1", "uri": uri, "alias": "lab",
                "experiment_ids": [experiment], "metrics": [{"name": "jitter", "fixed_step": 0}, {"name": "cost"}],
                "artifacts": ["results/report.txt"]}

    def execute(arm, **override):
        config.write_bytes(canonical({**settings, **override}))
        args = parser.parse_args(["--project", str(project.path), "track", plan_id, arm, "--seed", "11",
                                  "--tracking-config", str(config), "--run-id", ids[arm]])
        return tracking.execute(args, project)

    log = out / "mlflow-server.log"
    start = log.stat().st_size
    for override in ({"experiment_ids": []}, {"experiment_ids": ["0"]}, {"metrics": [{"name": "jitter"}]},
                     {"artifacts": ["missing.txt"]}):
        with pytest.raises(ValueError):
            execute("candidate", **override)
    assert project.status()["runs"] == 0 and project.status()["dataset_versions"] == 1
    execute("baseline")
    receipt = execute("candidate")
    assert execute("candidate")["reused"]
    assert receipt["metrics"] == {"jitter": 0.5, "cost": 11}
    traffic = log.read_text()[start:]
    requests = re.findall(r'"(GET|POST|PUT|DELETE|PATCH) (\S+) HTTP/', traffic)
    assert any("get-history" in path for _, path in requests)
    assert all(method == "GET" or method == "POST" and path.endswith("/runs/search")
               for method, path in requests)
    (out / "trialweft-import.json").write_bytes(canonical({"requests": len(requests), "receipt": receipt}))

    target = tmp_path / "copy"
    handoff_receipt = handoff(project, target)
    copy = Project(target)
    assert verify(copy, handoff_receipt["sha256"]) == handoff_receipt
    row = copy.experiments.get_run(receipt["run_id"])
    assert row["mlflow"] == {"alias": "lab", "experiment_id": experiment, "run_id": ids["candidate"]}
    assert row["parameters"]["tracking_snapshot_dataset_id"] == receipt["tracking_snapshot_dataset_id"]
    directory = tmp_path / "restored"
    copy.datasets.restore(receipt["tracking_snapshot_dataset_id"], directory)
    evidence = (directory / "snapshot.json").read_bytes()
    assert sha(evidence) == receipt["snapshot_sha256"] and b"do-not-retain" not in evidence
    assert json.loads(evidence)["verification"] == "unverified"
    assert (directory / "artifacts/results/report.txt").read_bytes() == artifact.read_bytes()
    comparison = copy.decisions.compare(plan_id)
    assert comparison["mean_delta"] is None and comparison["blockers"]  # Seed 22 is still missing.


def test_corrupted_retained_evidence_is_not_replaced_on_retry(offline):
    project, _, ingest = offline
    receipt = ingest()
    snapshot = project.root / "datasets" / "objects" / receipt["snapshot_sha256"]
    snapshot.write_text("damaged")
    with pytest.raises(ValueError):
        ingest()
    assert snapshot.read_text() == "damaged"
    assert project.status()["runs"] == 1


def test_retry_after_dataset_saved_before_attempt(offline, monkeypatch):
    project, _, ingest = offline
    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            raise RuntimeError("interrupted")

        patch.setattr(project.experiments, "run", interrupt)
        with pytest.raises(RuntimeError):
            ingest()
    evidence, = project.datasets.list(tracking.DATASET)
    assert project.status()["runs"] == 0
    receipt = ingest()
    assert receipt["tracking_snapshot_dataset_id"] == evidence["id"]
    assert project.status()["runs"] == 1 and project.status()["dataset_versions"] == 2
