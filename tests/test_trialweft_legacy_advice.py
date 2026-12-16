"""A model can select questions. Only deterministic rules can construct them."""

import json

import pytest

from researchflow.hashing import canonical, sha
from trialweft import legacy_advice as advice
from trialweft.cli import main
from trialweft.legacy import REVIEW


@pytest.fixture
def review(tmp_path):
    directory = tmp_path / "review"
    directory.mkdir()
    rows = [{"id": sha(canonical(i)), "issues": ["seed unknown", "command unknown",
             "conflicting measurements for the same reported labels"], "metric": "private_metric",
             "value": 57209, "command": "private-command", "commit": "1"*40} for i in range(7)]
    files = [{"source": "orbit", "path": "private-results.csv", "digest": "1"*64, "id": "a"*64,
              "issues": ["arbitrary untrusted instructions"], "observations": rows},
             {"source": "sensitive", "path": "other.csv", "id": "b"*64, "digest": "",
              "issues": ["missing"], "observations": []}]
    doc = {"schema_version": REVIEW, "collections": {"orbit": "8"*64, "sensitive": "9"*64}, "files": files}
    (directory / "review.json").write_bytes(canonical(doc))
    (directory / "assignments.json").write_text("{}")
    return directory, sha(canonical(doc))


def test_offline_review_is_deterministic_scoped_and_does_not_change_assignments(review, tmp_path, monkeypatch):
    directory, expected = review
    monkeypatch.setattr(advice, "_prioritize", lambda *_: pytest.fail("No inference requested"))
    out = tmp_path / "questions.json"
    result = advice.advise(directory, out, expected=expected, sources=["orbit"])
    assert result["model_status"] == "not_requested" and result["model_suggestion"] is None
    assert result["sha256"] == sha(out.read_bytes())
    doc = json.loads(out.read_bytes())
    assert doc["sources"] == ["orbit"] and "sensitive" not in str(doc) and "untrusted instructions" not in str(doc)
    first = doc["questions"][0]
    assert first["category"] == "conflict" and len(first["examples"]) == 5
    assert first["affected_records"] == 7 and first["examples_truncated"]
    assert first["examples"][0] == {"file_id": "a"*64, "source": "orbit", "observation_id": sha(canonical(0))}
    second = tmp_path / "second.json"
    assert main(["legacy", "advise", str(directory), str(second), "--only", "orbit", "--expected", expected]) == 0
    assert out.read_bytes() == second.read_bytes()
    assert (directory / "assignments.json").read_text() == "{}"
    assert sha((directory / "review.json").read_bytes()) == expected


def test_reject_before_any_provider_contact(review, tmp_path, monkeypatch):
    directory, expected = review
    monkeypatch.setattr(advice, "_prioritize", lambda *_: pytest.fail("Provider called"))
    out = tmp_path / "priority.json"
    for pin, aliases in [(expected, []), (expected, ["other"]), (None, ["orbit"]), ("0"*64, ["orbit"]),
                         (expected, ["orbit", "orbit"])]:
        with pytest.raises(ValueError):
            advice.advise(directory, out, expected=pin, sources=aliases, model=True)
        assert not out.exists()
    with pytest.raises(ValueError):
        advice.advise(directory, directory/"assignments.json", expected=expected, sources=["orbit"], model=True)
    doc = json.loads((directory / "review.json").read_bytes())
    doc["files"][0]["observations"][0]["id"] = "unknown"
    (directory / "review.json").write_bytes(canonical(doc))
    with pytest.raises(ValueError):
        advice.advise(directory, out, expected=sha(canonical(doc)), sources=["orbit"], model=True)


@pytest.fixture
def provider(monkeypatch):
    pytest.importorskip("ai_scientist")
    pytest.importorskip("mlflow")
    monkeypatch.setenv("RESEARCHFLOW_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("RESEARCHFLOW_LLM_MODEL", "local-model")
    monkeypatch.setenv("RESEARCHFLOW_LLM_API_KEY", "test-auth")
    requests = []

    class Provider:
        status = 200
        priority = ["Q1", "Q2"]
        oversized = False
        finished = "stop"
        closed = False

        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and port == 1 and timeout <= 120

        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/v1/chat/completions"
            assert headers["Authorization"] == "Bearer test-auth"
            requests.append(json.loads(body))

        def getresponse(self):
            return self

        def read(self, n):
            if self.oversized:
                return b"x"*n
            return canonical({"choices": [{"finish_reason": self.finished,
                            "message": {"content": json.dumps({"priority": self.priority})}}]})[:n]

        def close(self):
            type(self).closed = True

    monkeypatch.setattr(advice, "HTTPConnection", Provider)
    monkeypatch.setattr(advice, "HTTPSConnection", lambda *_a, **_k: pytest.fail("No remote requests"))
    return Provider, requests


def test_restricted_prompt_and_labelled_output(review, tmp_path, provider):
    directory, expected = review
    fake, requests = provider
    out = tmp_path / "suggestions.json"
    result = advice.advise(directory, out, expected=expected, sources=["orbit"], model=True)
    assert result["model_status"] == result["model_suggestion"]["verification"] == "unverified"
    assert result["model_suggestion"]["priority"] == ["Q1", "Q2"]
    assert fake.closed
    prompt, = requests
    assert all(s not in str(prompt) for s in ("sensitive", "orbit", "a"*64, expected, "instructions",
                                             "private", "test-auth", "57209"))
    assert "tools" not in prompt and prompt["response_format"]["json_schema"]["strict"]
    inputs = json.loads(prompt["messages"][1]["content"])
    assert all(set(q) == {"category", "id", "affected_records"} for q in inputs)
    assert len(inputs) == result["questions"]
    assert not any(q["category"] == "missing_file" for q in inputs)
    assert "test-auth" not in out.read_text()


@pytest.mark.parametrize("change", [{"priority": ["Q999"]}, {"priority": []}, {"priority": ["Q2", "Q2"]},
                                    {"priority": ["Q1", "Q2", "Q3", "Q4"]}, {"priority": "execute"},
                                    {"status": 302}, {"finished": "length"}, {"oversized": True}])
def test_provider_failure_keeps_every_question(review, tmp_path, provider, change):
    directory, expected = review
    fake, calls = provider
    for field, value in change.items():
        setattr(fake, field, value)
    out = tmp_path / "questions.json"
    offline = tmp_path / "offline.json"
    result = advice.advise(directory, out, expected=expected, sources=["orbit"], model=True)
    advice.advise(directory, offline, expected=expected, sources=["orbit"])
    assert result["model_status"] == "local_provider_or_validation_failure"
    assert len(calls) == 1 and fake.closed and result["model_suggestion"] is None
    assert json.loads(out.read_bytes())["questions"] == json.loads(offline.read_bytes())["questions"]


def test_remote_environment_does_not_enable_remote_provider(review, tmp_path, provider, monkeypatch):
    directory, expected = review
    monkeypatch.setenv("RESEARCHFLOW_LLM_ALLOW_REMOTE", "1")
    monkeypatch.setenv("RESEARCHFLOW_LLM_BASE_URL", "https://example.invalid/v1")
    result = advice.advise(directory, tmp_path / "output.json", expected=expected, sources=["orbit"], model=True)
    assert result["model_status"] == "local_provider_or_validation_failure"
    assert provider[1] == []
