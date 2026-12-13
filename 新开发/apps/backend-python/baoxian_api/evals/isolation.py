from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from collections.abc import Mapping
from urllib.parse import unquote, urlsplit

from .models import ModelMode, ResourceMode, json_data


class IsolationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class EvalIsolationConfig:
    """Explicit write targets handed to the suite, without application defaults."""

    database: str
    bucket_prefix: str
    queue: str
    state_dir: Path
    profile: str


def _business_databases():
    names = {
        "baoxian_product", "baoxian_crawl", "baoxian_product_test", "baoxian_crawl_test",
        "mysql", "information_schema", "performance_schema", "sys",
    }
    for key in ("DATABASE_URL", "CRAWL_DATABASE_URL", "TEST_DATABASE_URL", "TEST_CRAWL_DATABASE_URL"):
        try:
            name = unquote(urlsplit(os.environ.get(key, "")).path).strip("/").casefold()
        except ValueError:
            raise IsolationError(f"Cannot verify isolation against {key}") from None
        if name:
            names.add(name)
    return names


def _state_dir(value):
    if not value or not str(value).strip():
        raise IsolationError("isolated_write requires an explicit state_dir")
    supplied = Path(value).expanduser()
    if not supplied.is_absolute():
        raise IsolationError("isolation state_dir must be an absolute path")
    target = supplied.resolve()
    new_dev = Path(__file__).resolve().parents[4]
    reserved = [Path.home() / ".hermes"]
    reserved.extend(Path(value).expanduser() for key in (
        "HERMES_HOME", "BAOXIAN_STATE_DIR", "INSURANCE_CONVERSATION_DIR",
        "INSURANCE_IDENTITY_DB", "INSURANCE_BUSINESS_DB",
    ) if (value := os.environ.get(key)))
    if target in (new_dev, new_dev / ".runtime", Path.home()) or target in new_dev.parents:
        raise IsolationError("isolation state_dir overlaps a business state directory")
    for path in reserved:
        path = path.resolve()
        if target == path or target.is_relative_to(path) or path.is_relative_to(target):
            raise IsolationError("isolation state_dir overlaps a business state directory")
    if target.exists() and not target.is_dir():
        raise IsolationError("isolation state_dir must point to a directory")
    return target


def _verify_targets(config):
    if config is None:
        raise IsolationError("isolated_write requires an explicit isolation config")
    reserved = {
        "database": _business_databases(),
        "bucket_prefix": {"baoxian-documents", "baoxian-documents-dev-v2",
                          os.environ.get("MINIO_BUCKET", "").strip().casefold()},
        "queue": {"crawl", "crawl-dev-v2", os.environ.get("CRAWL_QUEUE_NAME", "").strip().casefold()},
        "profile": {"default", "dev", "production", "prod",
                    os.environ.get("HERMES_PROFILE", "").strip().casefold()},
    }
    for field, names in reserved.items():
        value = getattr(config, field)
        if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", value):
            raise IsolationError(f"isolated_write requires an explicit isolation {field}")
        folded = value.casefold()
        if folded in names or (field == "bucket_prefix" and any(
            name.startswith(folded) for name in names
        )):
            raise IsolationError(f"isolation {field} targets a business default")
    return replace(config, state_dir=_state_dir(config.state_dir))


def validate_modes(specs, resource_mode, model_mode, isolation=None, provider_config=None):
    for spec in specs:
        if resource_mode not in spec.allowed_resource_modes:
            raise IsolationError(f"Suite {spec.suite_id} disallows resource mode {resource_mode}")
        if model_mode not in spec.allowed_model_modes:
            raise IsolationError(f"Suite {spec.suite_id} disallows model mode {model_mode}")
        if resource_mode != ResourceMode.ISOLATED_WRITE and spec.side_effects.writes:
            raise IsolationError(f"Suite {spec.suite_id} declares writes and requires isolated_write")
    if resource_mode == ResourceMode.ISOLATED_WRITE:
        isolation = _verify_targets(isolation)
    elif isolation is not None:
        raise IsolationError("An isolation config requires isolated_write resource mode")
    if model_mode == ModelMode.PROVIDER:
        if not isinstance(provider_config, Mapping) or not provider_config:
            raise IsolationError("provider model mode requires explicit provider config")
    elif provider_config is not None:
        raise IsolationError("A provider config requires provider model mode")
    return isolation


def isolation_fingerprint(isolation):
    if isolation is None:
        return None
    target = json_data(isolation)
    target["state_dir"] = os.path.normcase(target["state_dir"])
    return sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()


def validate_resume(meta, *, suite_ids, resource_mode, model_mode, input_fingerprint, isolation):
    if meta["isolation_fingerprint"] != isolation_fingerprint(isolation):
        raise IsolationError("Resume isolation target differs from the saved run")
    if isolation is not None and not isolation.state_dir.is_dir():
        raise IsolationError("Resume isolation state_dir is missing")
    if tuple(meta["suite_ids"]) != suite_ids:
        raise IsolationError("Resume suite selection differs from the saved run")
    if (meta["resource_mode"], meta["model_mode"]) != (resource_mode, model_mode):
        raise IsolationError("Resume resource or model mode differs from the saved run")
    if meta["input_fingerprint"] != input_fingerprint:
        raise IsolationError("Resume input fingerprint differs from the saved run")


_REDACTED = "[REDACTED]"
_SENSITIVE_NAME = re.compile(
    r"token|authorization|cookie|secret|password|passwd|apikey|accesskey|privatekey|"
    r"clientcredential|privatecontext|rawcontext|systemprompt|conversationhistory|"
    r"personid|userid|customerid|subjectid|tenantid|identitynumber|email|手机号|身份证|密钥|秘钥|密码",
    re.I,
)
_HEADER_LINE = re.compile(
    r"\b(?:(?:proxy[-_])?authorization|(?:set[-_])?cookie|"
    r"(?:private|raw)[_-]?context|system[_-]?prompt|conversation[_-]?history)"
    r"\s*[:=]\s*[^\r\n]+", re.I,
)
_ASSIGNMENT = re.compile(
    r"""(?P<key>[\w-]+)["']?\s*[:=]\s*(?:\[REDACTED\]|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;&}\]]+)"""
)
_BEARER = re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9+/=._~%-]+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_PASSWORD_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/@]+:[^\s/@]+@[^\s\"'<>]+", re.I)
_PATH = re.compile(
    r"""(?P<quote>["'])(?:[a-z]:[/\\]|\\\\|//|~/|/|(?:\./)?\.(?:runtime|hermes)[/\\]).*?(?P=quote)"""
    r"""|(?<![\w/])(?:[a-z]:[/\\]|\\\\|//|~[/\\]|/(?!/)|(?:\./)?\.(?:runtime|hermes)[/\\])"""
    r"""[^\s"'<>;,)\]}]+""", re.I,
)


def _sensitive(key):
    return _SENSITIVE_NAME.search(re.sub(r"[\W_]", "", key))


def _redact_text(value):
    def redact_assignment(match):
        if _sensitive(match["key"]):
            return f"{match['key']}={_REDACTED}"
        return match[0]

    value = _HEADER_LINE.sub(_REDACTED, value)
    value = _BEARER.sub(_REDACTED, value)
    value = _ASSIGNMENT.sub(redact_assignment, value)
    value = _PASSWORD_URL.sub(_REDACTED, value)
    value = _EMAIL.sub(_REDACTED, value)
    return _PATH.sub(_REDACTED, value)


def redact(value):
    """Copy diagnostic JSON while removing known credential and private fields."""
    if isinstance(value, Mapping):
        return {
            _redact_text(key): _REDACTED if _sensitive(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value
