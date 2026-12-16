import argparse
import json
import os

import pytest

from trialweft import Project, pins


@pytest.fixture
def study(tmp_path):
    project = Project.init(tmp_path / "lab")
    source = tmp_path / "measurements.csv"
    source.write_bytes(b"first")
    first = project.datasets.save("data", source)
    source.write_bytes(b"second")
    second = project.datasets.save("data", source, parents=(first["id"],))
    return project, first["id"], second["id"], tmp_path / "aliases.json"


def test_alias_change_does_not_change_frozen_plan(study):
    project, first, second, path = study
    pins.export(project, path, {"current": first})
    inputs = {"test": "@current", "training": second}
    frozen = pins.resolve(project, inputs, path)
    assert inputs["test"] == "@current"
    assert frozen == {"test": first, "training": second}
    original = project.experiments.plan("How accurate?", metric="score", inputs=frozen)
    assert original == project.experiments.plan("How accurate?", metric="score", inputs=pins.resolve(project, frozen))
    path.write_text(json.dumps({"schema_version": pins.SCHEMA, "aliases": {"current": second}}))
    updated = project.experiments.plan("How accurate?", metric="score", inputs=pins.resolve(project, inputs, path))
    assert updated["id"] != original["id"]
    path.unlink()
    assert project.experiments.get_plan(original["id"])["inputs"] == frozen
    assert project.experiments.get_plan(updated["id"])["inputs"]["test"] == second


@pytest.mark.parametrize("bad", ["current", "@Current", "@", "@../current", 123, None, ["x"], "a" * 63])
def test_no_guessing(study, bad):
    project, first, _, path = study
    pins.export(project, path, {"current": first})
    with pytest.raises(ValueError):
        pins.resolve(project, {"test": bad}, path)
    with pytest.raises(ValueError, match="--pins"):
        pins.resolve(project, {"test": "@current"})


@pytest.mark.parametrize("aliases", [{}, {"a": "@a"}, {"a": 9}, {"@bad": "a"*64},
                                    {"x": "a"*64, "X": "a"*64}])
def test_strict_alias_records(study, aliases):
    project, _, _, path = study
    path.write_text(json.dumps({"schema_version": pins.SCHEMA, "aliases": aliases}))
    with pytest.raises(ValueError):
        pins.check(project, path)


def test_duplicate_json_keys_extra_fields_and_paths(study, tmp_path):
    project, first, second, path = study
    path.write_text('{"schema_version":"trialweft.pins.v1","aliases":{"a":"%s","a":"%s"}}' % (first, second))
    with pytest.raises(ValueError, match="Duplicate"):
        pins.check(project, path)
    path.write_text(json.dumps({"schema_version": pins.SCHEMA, "aliases": {"a": first}, "extra": True}))
    with pytest.raises(ValueError):
        pins.check(project, path)
    path.unlink()
    pins.export(project, path, {"a": first})
    link = tmp_path / "link"
    link.symlink_to(path)
    directory = tmp_path / "alias"
    directory.symlink_to(tmp_path)
    for bad in (link, directory / path.name, project.root / "pins.json"):
        with pytest.raises(ValueError):
            pins.export(project, bad, {"a": first})
        with pytest.raises(ValueError):
            pins.check(project, bad)
    os.link(path, tmp_path / "other")
    with pytest.raises(ValueError):
        pins.check(project, path)


def test_references_versus_all_bytes(study):
    project, first, second, path = study
    pins.export(project, path, {"a": first, "b": second})
    key = project.datasets.get(second)["files"][0]["sha256"]
    (project.root / "datasets/objects" / key).write_bytes(b"damage")
    assert pins.resolve(project, {"input": "@a"}, path) == {"input": first}
    with pytest.raises(ValueError):
        pins.check(project, path)
    for item in ("@b", second):
        with pytest.raises(ValueError):
            pins.resolve(project, {"input": item}, path)
    with pytest.raises(ValueError):
        pins.export(project, path.parent / "unwritten", {"a": "f" * 64})
    assert not (path.parent / "unwritten").exists()


def test_hooks_and_create_only(study):
    project, first, second, path = study
    parser = argparse.ArgumentParser()
    pins.register(parser.add_subparsers(dest="command"))
    args = ["pins", "export", str(path), "--pin", f"current={first}"]
    with pytest.raises(ValueError):
        pins.execute(parser.parse_args(args + ["--pin", f"current={second}"]), project)
    assert not path.exists()
    result = pins.execute(parser.parse_args(args), project)
    assert result == pins.execute(parser.parse_args(["pins", "check", str(path)]), project)
    with pytest.raises(FileExistsError):
        pins.export(project, path, {"current": second})
    assert pins.check(project, path)["aliases"]["current"] == first


def test_study_commands_freeze_ids_with_explicit_mapping(study):
    from trialweft.cli import execute, parser

    project, first, second, path = study

    def call(*args):
        return execute(parser().parse_args(["--project", str(project.path), *args]))

    call("pins", "export", str(path), "--pin", f"current={first}")
    assert call("pins", "check", str(path))["aliases"] == {"current": first}
    command = ("study", "plan", "How accurate?", "--metric", "score", "--input", "test=@current",
               "--input", f"train={second}")
    with pytest.raises(ValueError):
        call(*command)
    assert project.experiments.plans() == []
    plan = call(*command, "--pins", str(path))
    assert plan["inputs"] == {"test": first, "train": second}
