"""Exercise each provider request with a recording transport. Never contact a service."""

import json

import pytest

from researchflow.hashing import canonical
from trialweft import graph_assistant, legacy_advice
from trialweft.model_catalog import PROFILE, normalize

CONTEXT = {"observations": [{"attempt": "A1"}]}
EVIDENCE = [{"label": "S1", "kind": "decision", "project": "test", "status": "open",
             "title": "Baseline", "excerpt": "Test baseline."}]
QUESTIONS = [{"id": "Q1", "category": "integrity", "affected_records": 1}]


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    pytest.importorskip("ai_scientist")
    pytest.importorskip("mlflow")
    from researchflow import narrative_model as nm

    monkeypatch.delenv("RESEARCHFLOW_LLM_ALLOW_REMOTE", raising=False)
    monkeypatch.setenv("RESEARCHFLOW_LLM_MODEL", "fallback")
    monkeypatch.setenv("RESEARCHFLOW_LLM_BASE_URL", "http://localhost:2000/v1")
    monkeypatch.setenv("RESEARCHFLOW_LLM_API_KEY", "fallback-key")
    monkeypatch.setenv("LAB_MODEL_API_KEY", "fixture-key")
    profile = tmp_path / "models.json"
    monkeypatch.setenv("TRIALWEFT_MODEL_PROFILE", str(profile))
    catalog = normalize(canonical([
        {"id": "lab/tiny", "base_url": "http://localhost:8000/v1/chat/completions",
         "key_env": "LAB_MODEL_API_KEY", "variants": {"fast": {"thinking": False}}},
        {"id": "reason", "url": "http://127.0.0.1:8100/v2", "reasoning_levels": ["high"]},
        {"id": "hosted", "url": "https://models.example:444/api/v1"},
    ]))

    def configure(**choices):
        selections = {k: {"index": v[0], "variant": v[1]} if v else None for k, v in choices.items()}
        profile.write_bytes(canonical({"schema_version": PROFILE, "catalog": catalog, "selections": selections}))
        profile.chmod(0o600)

    calls = []

    class Recorder:
        status = 200

        def __init__(self, host, port, timeout):
            self.address = (host, port)

        def request(self, method, path, body, headers):
            assert method == "POST"
            assert b"fixture-key" not in body and b"fallback-key" not in body
            payload = json.loads(body)
            assert payload["stream"] is False and "tools" not in payload
            schema = payload["response_format"]["json_schema"]["name"]
            self.output = {"review_priority": {"priority": ["Q1"]},
                           "research_narrative": {**dict.fromkeys(nm._FIELDS, "Test note."),
                                                  "assessment": "inconclusive", "citations": ["A1"]},
                           "evidence_brief": {**dict.fromkeys(graph_assistant._FIELDS, "Test note."),
                                              "citations": ["S1"]}}[schema]
            calls.append((self.address, path, headers.get("Authorization"), payload))

        def getresponse(self):
            return self

        def read(self, limit):
            return canonical({"choices": [{"message": {"content": json.dumps(self.output)}}]})[:limit]

        def close(self):
            pass

    for module in (nm, graph_assistant, legacy_advice):
        monkeypatch.setattr(module, "HTTPConnection", Recorder)
        monkeypatch.setattr(module, "HTTPSConnection", Recorder)
    return nm, configure, calls


def test_component_requests(runtime):
    nm, configure, calls = runtime
    configure(graph=(0, "fast"), legacy=(1, "high"), historical=(0, "default"), narrative=(1, "default"))
    graph_assistant._draft("Question", EVIDENCE, None)
    legacy_advice._prioritize(QUESTIONS)
    nm.generate(CONTEXT, local_only=True)
    nm.generate(CONTEXT)
    graph, legacy, historical, narrative = calls
    assert graph[:3] == historical[:3] == (("127.0.0.1", 8000), "/v1/chat/completions", "Bearer fixture-key")
    assert narrative[:3] == legacy[:3] == (("127.0.0.1", 8100), "/v2/chat/completions", None)
    assert graph[3]["model"] == historical[3]["model"] == "lab/tiny"
    assert narrative[3]["model"] == legacy[3]["model"] == "reason"
    assert graph[3]["chat_template_kwargs"] == {"enable_thinking": False}
    assert legacy[3]["reasoning_effort"] == "high"
    for request in [historical, narrative]:
        assert not {"reasoning_effort", "chat_template_kwargs"} & request[3].keys()


def test_remote_consent_remains_component_specific(runtime, monkeypatch):
    nm, configure, calls = runtime
    for component in ("historical", "legacy"):
        configure(**{component: (2, "default")})
        with pytest.raises(nm.NarrativeError, match="Invalid private model profile"):
            nm._request_config(component)
    configure(graph=(2, "default"), narrative=(2, "default"))
    origin = "https://models.example:444"
    with pytest.raises(ValueError):
        graph_assistant._draft("Question", EVIDENCE, origin)
    assert not nm.configured()
    monkeypatch.setenv("RESEARCHFLOW_LLM_ALLOW_REMOTE", "1")
    for consent in (None, "https://wrong.example", "https://models.example"):
        with pytest.raises(ValueError):
            graph_assistant._draft("Question", EVIDENCE, consent)
    with pytest.raises(ValueError):
        legacy_advice._prioritize(QUESTIONS)
    with pytest.raises(nm.NarrativeError):
        nm.generate(CONTEXT, local_only=True)
    assert not calls
    graph_assistant._draft("Question", EVIDENCE, origin)
    nm.generate(CONTEXT)
    assert len(calls) == 2
    assert all(call[:3] == (("models.example", 444), "/api/v1/chat/completions", None) for call in calls)


def test_no_implicit_fallback(runtime, monkeypatch):
    nm, configure, calls = runtime
    configure(narrative=None)
    assert not nm.provider_requested() and not nm.configured()
    with pytest.raises(nm.NarrativeError):
        nm.generate(CONTEXT)
    configure(narrative=(0, "fast"))
    monkeypatch.delenv("LAB_MODEL_API_KEY")
    assert nm.provider_requested() and not nm.configured()
    with pytest.raises(nm.NarrativeError):
        nm.generate(CONTEXT)
    monkeypatch.setenv("TRIALWEFT_MODEL_PROFILE", "")
    assert not nm.configured() and not calls
    monkeypatch.delenv("TRIALWEFT_MODEL_PROFILE")
    nm.generate(CONTEXT)
    assert calls[0][2] == "Bearer fallback-key" and calls[0][3]["model"] == "fallback"


def test_route_receipts_for_selected_models(runtime, monkeypatch):
    from pathlib import Path
    from trialweft.model_picker import describe
    import os

    nm, configure, calls = runtime
    configure(graph=(0, "fast"), legacy=(1, "high"), historical=(0, "default"), narrative=(1, "default"))
    components = describe(Path(os.environ["TRIALWEFT_MODEL_PROFILE"]))["components"]
    results = {"graph": graph_assistant._draft("Question", EVIDENCE, None),
               "legacy": legacy_advice._prioritize(QUESTIONS),
               "narrative": nm.generate(CONTEXT)[1],
               "historical": nm.generate(CONTEXT, local_only=True)[1]}
    for component, receipt in results.items():
        assert receipt["model_route_sha256"] == components[component]["model_route_sha256"]
        assert receipt["model_options"] == components[component]["options"]
    assert len({r["model_route_sha256"] for r in results.values()}) == 4
    assert all(item not in json.dumps(results) for item in ("fixture-key", "localhost", "127.0.0.1"))
    monkeypatch.setenv("LAB_MODEL_API_KEY", "a-different-key")
    again = graph_assistant._draft("Question", EVIDENCE, None)
    assert again == results["graph"]
    assert calls[-1][2] == "Bearer a-different-key"
