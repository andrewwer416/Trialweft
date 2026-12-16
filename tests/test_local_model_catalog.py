"""Catalog parsing and profile validation must work without model integrations."""

import pytest

from researchflow.hashing import canonical
from trialweft.model_catalog import PROFILE, normalize, selected, validate_profile

LOCAL = {"id": "tiny", "endpoint": "http://localhost:8000/v1/chat/completions"}


def test_portable_catalog_and_provider_map(monkeypatch):
    monkeypatch.setenv("LAB_MODEL_API_KEY", "never-read")
    catalog = normalize(canonical({"provider": {"lab": {
        "npm": "@ai-sdk/openai-compatible",
        "options": {"baseURL": "https://models.example/v1/", "apiKey": "{env:LAB_MODEL_API_KEY}"},
        "models": {"tiny": {"id": "lab/model-v1", "name": "Lab",
                            "options": {"chat_template_kwargs": {"enable_thinking": False}},
                            "variants": {"deep": {"reasoningEffort": "high",
                                                   "chatTemplateKwargs": {"enableThinking": True}}}},
                   "local": {"options": {"baseUrl": "http://localhost:1234", "key_env": ""}}},
    }}}))
    local, lab = catalog["models"]
    assert lab == {"id": "lab/model-v1", "name": "Lab", "base_url": "https://models.example/v1",
                   "key_env": "LAB_MODEL_API_KEY", "variants": {
                       "default": {"chat_template_kwargs": {"enable_thinking": False}},
                       "deep": {"reasoning_effort": "high", "chat_template_kwargs": {"enable_thinking": True}}}}
    assert local["base_url"] == "http://localhost:1234" and local["key_env"] == ""
    assert local["variants"] == {"default": {}}
    assert normalize(canonical(catalog)) == catalog


def test_flat_catalog():
    raw = [{**LOCAL, "reasoning_levels": ["low", "medium"], "thinking": False}]
    catalog = normalize(canonical(raw))
    assert normalize(canonical({"models": raw})) == normalize(canonical(catalog)) == catalog
    model, = catalog["models"]
    assert model["base_url"] == "http://localhost:8000/v1"
    assert model["variants"]["low"] == {"reasoning_effort": "low", "chat_template_kwargs": {"enable_thinking": False}}


@pytest.mark.parametrize("patch", [
    {"endpoint": "https://user:password@example.org/v1"}, {"endpoint": "http://example.org/v1"},
    {"endpoint": "http://[::1]bad"}, {"endpoint": "https://example.org/chat/completions/chat/completions"},
    {"endpoint": "https://example.org/v1?auth=test"}, {"key_env": "HOME"},
    {"key_env": "TRIALWEFT_CATALOG_TOKEN"}, {"key_env": "UNRELATED_TOKEN"}, {"options": {"apiKey": "sensitive"}},
    {"thinking": 1}, {"reasoning_levels": ["not-valid"]}, {"variants": {"deep": {"messages": []}}},
    {"variants": {"deep": {"options": {"tools": []}}}}, {"variants": {"deep": {"chat_template_kwargs": {
        "enable_thinking": True, "other": "sensitive"}}}},
])
def test_invalid_catalog(patch):
    with pytest.raises(ValueError) as invalid:
        normalize(canonical([{**LOCAL, **patch}]))
    assert "sensitive" not in str(invalid.value)


def test_duplicate_keys_and_input_limit():
    for data in (b'{"models": [], "models": []}', b" " * (1 << 20) + b"[]"):
        with pytest.raises(ValueError):
            normalize(data)


@pytest.mark.parametrize("selection", [
    {"graph": {"index": True, "variant": "default"}}, {"graph": {"index": -1, "variant": "default"}},
    {"graph": {"index": 0, "variant": "unknown"}}, {"other": None},
    {"legacy": {"index": 0, "variant": "default", "options": {"stream": True}}},
])
def test_invalid_selections(selection):
    with pytest.raises(ValueError):
        validate_profile({"schema_version": PROFILE, "catalog": normalize(canonical([LOCAL])), "selections": selection})


def test_profile_is_private_canonical_and_explicit(tmp_path, monkeypatch):
    profile = tmp_path / "profile.json"
    profile.write_bytes(canonical({"schema_version": PROFILE, "catalog": normalize(canonical([LOCAL])),
                                   "selections": {"graph": {"index": 0, "variant": "default"}, "legacy": None}}))
    monkeypatch.setenv("TRIALWEFT_MODEL_PROFILE", str(profile))
    profile.chmod(0o644)
    with pytest.raises(ValueError):
        selected("graph")
    profile.chmod(0o600)
    assert selected("graph") == ("http://localhost:8000/v1", "tiny", "", {})
    assert selected("legacy") is None and selected("historical") is None
    link = tmp_path / "link"
    link.symlink_to(profile)
    monkeypatch.chdir(tmp_path)
    for path in [str(link), profile.name, ""]:
        monkeypatch.setenv("TRIALWEFT_MODEL_PROFILE", path)
        with pytest.raises(ValueError):
            selected("graph")



def test_profile_rejects_modified_nested_options_and_remote_local_components():
    catalog = normalize(canonical([{**LOCAL, "endpoint": "https://models.example/v1",
                                    "variants": {"disabled": {"disabled": True}}}]))
    assert catalog["models"][0]["variants"] == {"default": {}}
    profile = {"schema_version": PROFILE, "catalog": catalog, "selections": {}}
    for component in ("legacy", "historical"):
        with pytest.raises(ValueError, match="loopback"):
            validate_profile({**profile, "selections": {component: {"index": 0, "variant": "default"}}})
    catalog["models"][0]["variants"]["default"]["stream"] = True
    with pytest.raises(ValueError):
        validate_profile(profile)
