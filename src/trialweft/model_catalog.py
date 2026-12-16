"""Normalize operator model catalogs and resolve an explicitly enabled private profile."""

import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

from researchflow.hashing import canonical, read_json, sha

CATALOG = "trialweft.models.v1"
PROFILE = "trialweft.model-profile.v1"
COMPONENTS = ("graph", "legacy", "narrative", "historical")
_LIMIT = 1 << 20
_BASE = ("base_url", "baseURL", "baseUrl", "endpoint", "model_endpoint", "modelEndpoint", "url")
_KEY = ("key_env", "api_key_env", "apiKeyEnv")
_EFFORT = ("reasoningEffort", "reasoning_effort")
_TEMPLATE = ("chat_template_kwargs", "chatTemplateKwargs")
_KEY_NAME = re.compile(r"(?:[A-Z][A-Z0-9_]{0,112}_API_KEY|TRIALWEFT_[A-Z0-9_]{1,100}_TOKEN)")
_LOCAL = {"localhost", "127.0.0.1", "::1"}


def _require(condition, message="Invalid model catalog"):
    if not condition:
        raise ValueError(message)


def _one(record, names, fallback=None):
    values = [record[k] for k in names if k in record]
    _require(len(values) <= 1, "Multiple aliases for a model setting")
    return values[0] if values else fallback


def _base_url(base):
    _require(isinstance(base, str) and re.fullmatch(r"[!-~]{1,2048}", base)
             and not any(c in base for c in "?#\\%"), "Invalid model endpoint")
    try:
        parsed = urlsplit(base)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError("Invalid model endpoint") from None
    authority = f"[{host}]" if host and ":" in host else host
    if port is not None:
        authority = f"{authority}:{port}"
    _require(host and parsed.netloc.lower() == authority and port != 0
             and re.fullmatch(r"[A-Za-z0-9./_-]*", parsed.path)
             and ".." not in parsed.path.split("/")
             and (":" in host or re.fullmatch(r"[a-z0-9_.-]+", host))
             and (parsed.scheme == "https" or
                  (parsed.scheme == "http" and host in _LOCAL)),
             "Use a loopback or HTTPS model endpoint without credentials or query strings")
    root = base.rstrip("/").removesuffix("/chat/completions").rstrip("/")
    _require(not root.endswith("/chat/completions"), "Repeated chat completion path")
    return root


def _options(record, *, variant=False):
    options = record.get("options", {})
    _require(isinstance(options, dict))
    keys = (*_EFFORT, *_TEMPLATE, "thinking")
    if variant:
        _require(set(record) <= {*keys, "options"} and set(options) <= set(keys),
                 "Unsupported model variant setting")
    settings = {}
    for source in (record, options):
        if any(k in source for k in _EFFORT):
            effort = _one(source, _EFFORT)
            _require(effort in ("none", "minimal", "low", "medium", "high", "xhigh"),
                     "Invalid model reasoning effort")
            settings["reasoning_effort"] = effort
        if "thinking" in source:
            _require(type(source["thinking"]) is bool and not any(k in source for k in _TEMPLATE),
                     "Model thinking option must be boolean")
            settings["chat_template_kwargs"] = {"enable_thinking": source["thinking"]}
        if any(k in source for k in _TEMPLATE):
            template = _one(source, _TEMPLATE)
            _require(isinstance(template, dict) and len(template) == 1)
            toggle = _one(template, ("enable_thinking", "enableThinking"))
            _require(type(toggle) is bool, "Model thinking option must be boolean")
            settings["chat_template_kwargs"] = {"enable_thinking": toggle}
    return settings


def _model(record, identifier, provider):
    _require(isinstance(record, dict))
    model = _one(record, ("id", "model", "model_id", "modelId"), identifier)
    name = _one(record, ("name", "model_name", "modelName"), model)
    _require(isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,159}", model),
             "Invalid or missing model ID")
    _require(isinstance(name, str) and name.strip() and len(name) <= 200 and name.isprintable(),
             "Invalid model name")
    base, key, defaults, variants = None, "", {}, {}
    for layer in (provider, record):
        inherited_base, inherited_key = base, key
        defaults.update(_options(layer))
        for source in (layer.get("options", {}), layer):
            base = _one(source, _BASE, base)
            if "apiKey" in source or "api_key" in source:
                ref = _one(source, ("apiKey", "api_key"))
                match = isinstance(ref, str) and re.fullmatch(r"\{env:([A-Z0-9_]+)\}", ref)
                _require(match and not any(k in source for k in _KEY),
                         "Use a dedicated API key environment reference")
                key = match[1]
            else:
                key = _one(source, _KEY, key)
            _require(isinstance(key, str) and key != "TRIALWEFT_CATALOG_TOKEN"
                     and (not key or _KEY_NAME.fullmatch(key)),
                     "Use a dedicated uppercase *_API_KEY or TRIALWEFT_*_TOKEN variable")
        if inherited_key and key and inherited_base != base:
            explicit = any(k in group for group in (layer, layer.get("options", {}))
                           for k in (*_KEY, "apiKey", "api_key"))
            _require(explicit, "Overriding a credentialed provider endpoint requires an explicit model key_env "
                               "or an empty key_env to disable authentication")
        levels = _one(layer, ("reasoning_levels", "reasoningLevels"), [])
        _require(isinstance(levels, list) and len(levels) <= 64 and all(isinstance(level, str) for level in levels),
                 "Invalid reasoning levels")
        for level in levels:
            variants[level] = {"reasoning_effort": level}
        choices = layer.get("variants", {})
        _require(isinstance(choices, dict) and len(choices) <= 64)
        variants.update(choices)
    _require(len(variants.keys() | {"default"}) <= 64, "Too many model variants")
    normalized = {"default": defaults}
    for label, choice in variants.items():
        _require(isinstance(label, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,79}", label)
                 and isinstance(choice, dict), "Invalid model variant")
        if "disabled" in choice:
            _require(type(choice["disabled"]) is bool)
            if choice["disabled"]:
                _require(label != "default", "The default variant must remain available")
                continue
            choice = {k: v for k, v in choice.items() if k != "disabled"}
        normalized[label] = {**defaults, **_options(choice, variant=True)}
    return {"name": name, "id": model, "base_url": _base_url(base), "key_env": key, "variants": normalized}


def _catalog(doc):
    if isinstance(doc, list):
        doc = {"models": doc}
    _require(isinstance(doc, dict) and doc.get("schema_version", CATALOG) == CATALOG)
    providers = _one(doc, ("provider", "providers"), {"": doc})
    _require(isinstance(providers, dict))
    result = {"schema_version": CATALOG, "models": []}
    for provider in providers.values():
        _require(isinstance(provider, dict))
        models = _one(provider, ("models", "model"))
        _require(isinstance(models, (list, dict)))
        rows = models.items() if isinstance(models, dict) else ((None, row) for row in models)
        for identifier, row in rows:
            _require(len(result["models"]) < 512, "Too many models")
            result["models"].append(_model(row, identifier, provider))
    _require(result["models"], "No models in catalog")
    _require(len(canonical(result)) <= _LIMIT, "Normalized model catalog too large")
    return result


def normalize(raw: bytes, *, api_base=None, key_env="") -> dict:
    """Convert a JSON model list, models object or provider map to a portable catalog."""
    _require(isinstance(raw, bytes) and len(raw) <= _LIMIT, "Invalid model catalog size")
    try:
        doc = read_json(raw)
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("Invalid model catalog JSON") from None
    if api_base is not None:
        _require(isinstance(doc, dict) and isinstance(doc.get("data"), list) and doc.get("object", "list") == "list"
                 and all(isinstance(m, dict) and isinstance(m.get("id"), str) for m in doc["data"]),
                 "Use --api-base with a model list containing data and model IDs")
        # A discovery service supplies identifiers only. It cannot redirect requests or select secrets.
        doc = {"models": [{"id": m["id"], "base_url": api_base, "key_env": key_env} for m in doc["data"]]}
    else:
        _require(not key_env, "--key-env requires --api-base")
        if isinstance(doc, dict) and "data" in doc and "models" not in doc and "provider" not in doc:
            raise ValueError("For a data list of model IDs, specify the intended --api-base explicitly")
    return _catalog(doc)


def catalog_receipt(base, model, options):
    """Allow independent comparison of catalog routes without saving the endpoint or key."""
    if options is None:
        return {}
    route = {"base_url": base, "model": model, "options": options}
    return {"model_route_sha256": sha(canonical(route)), "model_options": options}


def local_endpoint(base):
    """The picker and profile validator must agree on the literal loopback rule."""
    parsed = urlsplit(base)
    return parsed.hostname in _LOCAL and not (parsed.scheme == "https" and parsed.hostname == "localhost")


def validate_profile(doc: dict) -> dict:
    """Require canonical models so indexes always refer to the operator's displayed choices."""
    _require(isinstance(doc, dict) and set(doc) == {"schema_version", "catalog", "selections"}
             and doc["schema_version"] == PROFILE and len(canonical(doc)) <= _LIMIT,
             "Invalid model profile")
    catalog = _catalog(doc["catalog"])
    _require(catalog == doc["catalog"], "Use a normalized model catalog")
    selections = doc["selections"]
    _require(isinstance(selections, dict) and set(selections) <= set(COMPONENTS),
             "Invalid model profile components")
    for component, choice in selections.items():
        if choice is None:
            continue
        _require(isinstance(choice, dict) and set(choice) == {"index", "variant"}
                 and type(choice["index"]) is int and 0 <= choice["index"] < len(catalog["models"])
                 and isinstance(choice["variant"], str)
                 and choice["variant"] in catalog["models"][choice["index"]]["variants"],
                 "Invalid model profile selection")
        if component in {"historical", "legacy"}:
            base = catalog["models"][choice["index"]]["base_url"]
            _require(local_endpoint(base),
                     "Historical and legacy advice require loopback models")
    return doc


def read_profile(path: Path):
    """Read a private canonical profile, independent of API keys and network state."""
    try:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > _LIMIT):
                raise ValueError
            payload = stream.read(_LIMIT + 1)
            if len(payload) > _LIMIT:
                raise ValueError
            profile = validate_profile(read_json(payload))
    except (ValueError, OSError, RuntimeError, OverflowError):
        raise ValueError("Invalid private model profile or permissions") from None
    return profile, sha(payload)


def selected(component: str):
    """Never fall back to another provider on failure."""
    profile, _ = read_profile(Path(os.environ["TRIALWEFT_MODEL_PROFILE"]))
    choice = profile["selections"].get(component)
    if choice is None:
        return None
    model = profile["catalog"]["models"][choice["index"]]
    return model["base_url"], model["id"], model["key_env"], model["variants"][choice["variant"]]
