"""Loopback L4 execution against the insurance HTTP API and pure MCP profiles."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx

from ...agent_runtime.gateway_client import _loopback_origin, _path_id
from ...hermes_isolated_profile import (
    build_isolated_hermes_env, render_isolated_config_yaml, sync_managed_profile,
)
from ..isolation import EvalIsolationConfig, validate_modes
from ..models import CaseStatus, EvalResult, ModelMode, ResourceMode, json_data, validate_id
from .l4_fidelity import ExpectedFact, assess_fidelity

_API = "/api/insurance"
_TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted"})
_TERMINAL_EVENTS = frozenset({"result", "run.completed", "run.failed", "run.cancelled", "run.interrupted"})
_ACK_LOST = (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError)
_NEW_DEV = Path(__file__).resolve().parents[5]


@dataclass(frozen=True, slots=True)
class ProfileLaunch:
    home: Path
    command: tuple[str, ...]
    env: Mapping[str, str] = field(repr=False)


def prepare_loopback_profile(
    *, isolation: EvalIsolationConfig, subject: str, source: Path, dependencies: Path,
    api_origin: str, model_base_url: str, model: str, gateway_port: int,
    gateway_key: str, mcp_token: str, crawl_enabled: bool = False,
    python: str = sys.executable, mcp_python: str = sys.executable, mcp_dependencies: Path | None = None,
) -> ProfileLaunch:
    """Prepare one fresh HERMES_HOME and the explicit command/env to start or restart it."""
    target = validate_modes((), ResourceMode.ISOLATED_WRITE, ModelMode.LOOPBACK, isolation)
    validate_id(subject)
    api_origin = _loopback_origin(api_origin)
    fake_model = urlsplit(model_base_url)
    if fake_model.path != "/v1" or fake_model.query or fake_model.fragment:
        raise ValueError("Loopback model must expose an explicit /v1 base URL")
    model_base_url = _loopback_origin(f"{fake_model.scheme}://{fake_model.netloc}") + "/v1"
    if not 0 < gateway_port < 65536 or not model or len(gateway_key) < 16 or not mcp_token:
        raise ValueError("Loopback profile requires a model, gateway port and separate API credentials")
    if not (source / "hermes_cli" / "main.py").is_file() or not dependencies.is_dir():
        raise ValueError("Hermes source and dependency paths must be explicit and readable")

    home = target.state_dir / f"{target.profile}-{subject}"
    home.mkdir(parents=True, exist_ok=False)
    config = _NEW_DEV / "config" / "hermes-insurance"
    sync_managed_profile(home, soul_template=config / "SOUL.md",
                         playbook_dir=config / "skills" / "insurance-response-playbook")
    backend = str(_NEW_DEV / "apps" / "backend-python")
    if mcp_dependencies is not None:
        backend = os.pathsep.join((backend, str(mcp_dependencies.resolve())))
    (home / "config.yaml").write_text(render_isolated_config_yaml(
        python_executable=mcp_python, mcp_base_url=api_origin, mcp_client_token=mcp_token,
        crawl_enabled=crawl_enabled, mcp_pythonpath=backend,
        model_default=model, model_provider="custom", model_base_url=model_base_url,
    ), encoding="utf-8")

    base_env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                if key in os.environ}
    env = build_isolated_hermes_env(base_env, hermes_home=home, api_port=gateway_port, api_key=gateway_key)
    # Eliminate user-level fallback configuration even if the upstream process needs a home directory.
    env.update({key: str(home) for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")})
    env.update(PYTHONPATH=os.pathsep.join((str(source.resolve()), str(dependencies.resolve()))),
               PYTHONUTF8="1", OPENAI_API_KEY="loopback-fixture", OPENAI_BASE_URL=model_base_url)
    return ProfileLaunch(home, (python, "-m", "hermes_cli.main", "gateway", "run", "--no-supervise"), env)


@dataclass(frozen=True, slots=True)
class TurnEvent:
    event_id: int | None
    name: str
    data: dict


def _parse_events(lines):
    event_id, name, data = None, "message", []
    for line in lines:
        if not line:
            if data:
                payload = json.loads("\n".join(data))
                if not isinstance(payload, dict):
                    raise ValueError("Expected a JSON object in the insurance SSE frame")
                yield TurnEvent(event_id, name, payload)
            event_id, name, data = None, "message", []
            continue
        label, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if label == "data":
            data.append(value)
        elif label == "event":
            name = value
        elif label == "id" and value.isascii() and value.isdecimal() and len(value) <= 18:
            event_id = int(value)


class L4Runner:
    """Use the public API for admission, recovery and trusted turn readback."""

    def __init__(self, api_origin: str, client_token: str, *, timeout: float = 5,
                 transport: httpx.BaseTransport | None = None):
        if not client_token:
            raise ValueError("Insurance API requires a profile-scoped client token")
        self._api = httpx.Client(base_url=_loopback_origin(api_origin), trust_env=False, timeout=timeout,
                                 headers={"Authorization": f"Bearer {client_token}"}, transport=transport)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._api.close()

    def submit(self, payload: Mapping) -> dict:
        if not isinstance(payload.get("request_id"), str) or not payload["request_id"]:
            raise ValueError("A stable request_id is required for safe replay")
        body = json_data(payload)
        try:
            response = self._api.post(f"{_API}/chat", json=body)
        except _ACK_LOST:
            response = self._api.post(f"{_API}/chat", json=body)
        response.raise_for_status()
        admission = response.json()
        if admission.get("request_id") != body["request_id"]:
            raise ValueError("Admission returned a different request ID")
        if body.get("conversation_id") and admission.get("conversation_id") != body["conversation_id"]:
            raise ValueError("Admission returned a different conversation ID")
        return admission

    def history(self, conversation_id: str) -> dict:
        response = self._api.get(f"{_API}/conversations/{_path_id(conversation_id)}")
        response.raise_for_status()
        return response.json(parse_float=Decimal)

    def wait(self, conversation_id: str, turn_id: str, *, timeout: float = 30) -> dict:
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            matches = [turn for turn in self.history(conversation_id)["turns"] if turn.get("turn_id") == turn_id]
            if len(matches) > 1:
                raise ValueError("Conversation history contains duplicate turn IDs")
            if matches and matches[0].get("status") in _TERMINAL:
                turn = matches[0]
                if turn.get("conversation_id", conversation_id) != conversation_id:
                    raise ValueError("Turn history returned a different conversation ID")
                return turn
            sleep(0.05)
        raise TimeoutError("Insurance turn did not settle before the deadline")

    def cancel(self, conversation_id: str, turn_id: str) -> dict:
        response = self._api.post(
            f"{_API}/conversations/{_path_id(conversation_id)}/turns/{_path_id(turn_id)}/cancel")
        response.raise_for_status()
        return response.json()

    def events(self, conversation_id: str, turn_id: str, *, last_event_id: int | None = None,
               reconnects: int = 2):
        path = f"{_API}/conversations/{_path_id(conversation_id)}/turns/{_path_id(turn_id)}/events"
        cursor = last_event_id
        for attempt in range(reconnects + 1):
            headers = {"Accept": "text/event-stream"}
            if cursor is not None:
                headers["Last-Event-ID"] = str(cursor)
            try:
                with self._api.stream("GET", path, headers=headers) as response:
                    if response.status_code == 409 and attempt < reconnects:
                        response.read()
                        if response.json().get("code") == "events_unavailable":
                            sleep(0.05)
                            continue
                    response.raise_for_status()
                    media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    if media_type != "text/event-stream":
                        raise ValueError("Insurance turn did not return an SSE stream")
                    for event in _parse_events(response.iter_lines()):
                        if event.data.get("turn_id", turn_id) != turn_id:
                            raise ValueError("Insurance event belonged to a different turn")
                        if event.event_id is not None:
                            if cursor is not None and event.event_id <= cursor:
                                continue
                            cursor = event.event_id
                        if event.name == "error":
                            break
                        yield event
                        if event.name in _TERMINAL_EVENTS or event.data.get("event") in _TERMINAL_EVENTS:
                            return
            except _ACK_LOST:
                if attempt == reconnects:
                    raise
        raise TimeoutError("Insurance SSE stream ended before a terminal event")

    def run_turn(self, payload: Mapping, expected: Sequence[ExpectedFact] = ()) -> EvalResult:
        admitted = self.submit(payload)
        turn = self.wait(admitted["conversation_id"], admitted["turn_id"])
        if turn.get("request_id") != admitted["request_id"]:
            raise ValueError("Settled turn returned a different request ID")
        return score_turn(turn, expected)


def score_turn(turn: Mapping, expected: Sequence[ExpectedFact]) -> EvalResult:
    receipt = turn.get("receipt")
    answer = turn.get("answer")
    fidelity = assess_fidelity(turn["turn_id"], receipt if isinstance(receipt, Mapping) else {},
                               expected, answer if isinstance(answer, str) else "")
    if turn.get("status") != "completed" or "failed" in (fidelity.structured_status, fidelity.text_status):
        status = CaseStatus.FAILED
    else:
        status = CaseStatus.PENDING_REVIEW
    metrics = {}
    if fidelity.coverage is not None:
        metrics["structured_coverage"] = fidelity.coverage
    if fidelity.verified:
        metrics["structured_match_rate"] = (
            sum(check.status == "passed" for check in fidelity.checks) / fidelity.verified
        )
    return EvalResult(status, deterministic_metrics=metrics, trace={
        "turn_id": turn["turn_id"],
        "turn_status": turn.get("status"),
        "fidelity": json_data(fidelity),
    })
