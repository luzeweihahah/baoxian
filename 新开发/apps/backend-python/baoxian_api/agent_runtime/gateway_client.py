"""Synchronous HTTP client for the local Hermes Gateway wire protocol."""

import ipaddress
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote, urlsplit

import httpx


class GatewayError(Exception):
    """Gateway request failed."""


class GatewayProtocolError(GatewayError):
    """A successful HTTP response did not carry the expected wire format."""


class GatewayResponseError(GatewayError):
    def __init__(self, status_code: int, code: str | None, message: str | None, retry_after: str | None):
        self.status_code = status_code
        self.code = code
        self.retry_after = retry_after
        super().__init__(message or f"Gateway HTTP {status_code}")


class GatewayRefusal(GatewayResponseError):
    """Native HTTP refusal, including authorization and request-key conflicts."""


class GatewayReattachRequired(GatewayResponseError):
    """Gateway reports an already queued admission. Continue through native reads."""


class GatewayUnavailable(GatewayError):
    """The Gateway transport or a service behind it is temporarily unavailable."""


class GatewayConnectionUnavailable(GatewayUnavailable):
    """The loopback connection failed or timed out."""


class GatewayServiceUnavailable(GatewayResponseError, GatewayUnavailable):
    """The listener responded with a service-unavailable HTTP status."""


def _response_error(response: httpx.Response) -> GatewayResponseError:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    envelope = payload.get("error") if isinstance(payload, dict) else None
    error = envelope if isinstance(envelope, dict) else {}
    status = response.status_code
    code = error.get("code")
    if status == 503 and code == "admission_queued":
        error_type = GatewayReattachRequired
    elif status in {502, 503, 504}:
        error_type = GatewayServiceUnavailable
    else:
        error_type = GatewayRefusal
    return error_type(status, code, error.get("message"), response.headers.get("Retry-After"))


def _loopback_origin(base_url: str) -> str:
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in base_url):
        raise ValueError("Gateway URL must be a loopback HTTP(S) origin")
    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.path not in {"", "/"}
        or "?" in base_url
        or "#" in base_url
        or "%" in parsed.netloc
    ):
        raise ValueError("Gateway URL must be a loopback HTTP(S) origin")
    # Resolve localhost ourselves so neither DNS nor a hosts file can change the destination.
    address = ipaddress.ip_address("127.0.0.1" if parsed.hostname == "localhost" else parsed.hostname)
    port = parsed.port
    if not address.is_loopback or port == 0:
        raise ValueError("Gateway URL must be a loopback HTTP(S) origin")
    host = f"[{address}]" if address.version == 6 else str(address)
    return f"{parsed.scheme}://{host}" + (f":{port}" if port is not None else "")


def _path_id(value: str) -> str:
    if not value or value in {".", ".."} or any(char in value for char in "/\\\r\n\x00"):
        raise ValueError("Gateway resource ID must be a single path segment")
    return quote(value, safe="")


def _visible_ascii(value: str) -> bool:
    return bool(value) and all(33 <= ord(char) <= 126 for char in value)


def _json_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GatewayProtocolError("Expected a Gateway JSON object")
    return value


class GatewayClient:
    """Reuse one authenticated loopback client across requests. Call close when finished."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ):
        origin = _loopback_origin(base_url)
        if not _visible_ascii(api_key):
            raise ValueError("Gateway API key must contain visible ASCII characters")
        self._client = httpx.Client(
            base_url=origin,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    @contextmanager
    def _request(self, method: str, path: str, **kwargs: Any) -> Iterator[httpx.Response]:
        try:
            with self._client.stream(method, path, **kwargs) as response:
                if not response.is_success:
                    response.read()
                    raise _response_error(response)
                yield response
        except httpx.RequestError as exc:
            raise GatewayConnectionUnavailable("Gateway connection unavailable") from exc

    def _json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        with self._request(method, path, **kwargs) as response:
            response.read()
            try:
                payload = response.json()
            except ValueError as exc:
                raise GatewayProtocolError("Invalid JSON from Gateway") from exc
            return _json_object(payload)

    def create_session(
        self, *, session_id: str | None = None, title: str | None = None
    ) -> dict[str, Any]:
        body = {}
        if session_id is not None:
            body["id"] = session_id
        if title is not None:
            body["title"] = title
        return self._json("POST", "/api/sessions", json=body)

    def list_sessions(self, *, limit: int = 50, offset: int = 0, source: str | None = None) -> dict[str, Any]:
        params = {"limit": str(limit), "offset": str(offset)}
        if source is not None:
            params["source"] = source
        return self._json("GET", "/api/sessions", params=params)

    def read_session(self, session_id: str) -> dict[str, Any]:
        return self._json("GET", f"/api/sessions/{_path_id(session_id)}")

    def read_session_history(
        self,
        session_id: str,
        *,
        include_compacted: bool = True,
        limit: int | None = None,
        offset: int = 0,
        order: str | None = None,
    ) -> dict[str, Any]:
        params = {"include_compacted": str(include_compacted).lower(), "offset": str(offset)}
        if limit is not None:
            params["limit"] = str(limit)
        if order is not None:
            params["order"] = order
        return self._json("GET", f"/api/sessions/{_path_id(session_id)}/messages", params=params)

    def start_run(
        self, session_id: str, message: str, *, idempotency_key: str, instructions: str | None = None
    ) -> dict[str, Any]:
        if not _visible_ascii(idempotency_key) or len(idempotency_key) > 255:
            raise ValueError("Idempotency-Key must be 1–255 visible ASCII characters")
        body = {"session_id": session_id, "input": message}
        if instructions is not None:
            body["instructions"] = instructions
        return self._json("POST", "/v1/runs", json=body, headers={"Idempotency-Key": idempotency_key})

    def run_status(self, run_id: str) -> dict[str, Any]:
        return self._json("GET", f"/v1/runs/{_path_id(run_id)}")

    def stop_run(self, run_id: str) -> dict[str, Any]:
        return self._json("POST", f"/v1/runs/{_path_id(run_id)}/stop")

    def resolve_unknown(self, run_id: str, *, admission_id: str, execution_generation: int) -> dict[str, Any]:
        return self._json(
            "POST", f"/v1/runs/{_path_id(run_id)}/resolve-unknown",
            json={"admission_id": admission_id, "execution_generation": execution_generation},
        )

    def run_events(self, run_id: str, *, last_event_id: int | None = None) -> Iterator[dict[str, Any]]:
        """Stream complete native SSE payloads. Reconnect with the last observed seq."""
        headers = {"Accept": "text/event-stream"}
        if last_event_id is not None:
            headers["Last-Event-ID"] = str(last_event_id)
        with self._request("GET", f"/v1/runs/{_path_id(run_id)}/events", headers=headers) as response:
            if response.headers.get("Content-Type", "").split(";")[0].strip().lower() != "text/event-stream":
                raise GatewayProtocolError("Expected a Gateway event stream")
            data: list[str] = []
            for line in response.iter_lines():
                if not line and data:
                    try:
                        payload = json.loads("\n".join(data))
                    except ValueError as exc:
                        raise GatewayProtocolError("Invalid JSON in Gateway event stream") from exc
                    data.clear()
                    yield _json_object(payload)
                elif line.startswith("data:"):
                    data.append(line[5:].removeprefix(" "))
