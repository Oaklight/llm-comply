"""HTTP client helpers for compliance testing."""

from __future__ import annotations

import atexit
import json
from typing import Any

from llm_comply._vendor.httpclient import (
    Client,
    Response,
    StreamingResponse,
)
from llm_comply._vendor.sse import EventSource

from .config import ComplianceConfig
from .schema import TERMINAL_EVENTS

# Bound on a buffered (non-streaming) response body, so a misbehaving
# gateway cannot exhaust memory.
MAX_RESPONSE_BYTES = 64 * 1024 * 1024

_client: Client | None = None


def _get_client() -> Client:
    global _client
    if _client is None:
        _client = Client()
    return _client


def close_client() -> None:
    """Close the shared HTTP client and its connection pool.

    Safe to call multiple times. Called by the web server's on_shutdown
    hook and registered via atexit as a safety net for the CLI path.
    """
    global _client
    if _client is not None:
        try:
            _client.close()
        except Exception:
            pass
        _client = None


atexit.register(close_client)


def make_request(
    config: ComplianceConfig,
    endpoint: str,
    body: dict[str, Any],
    streaming: bool = False,
) -> tuple[int, Any, list[dict[str, Any]] | None]:
    """Send a POST request to the compliance target.

    Returns:
        (status_code, response_body_or_final, sse_events_or_None)
    """
    base = config.base_url
    if endpoint.startswith("/v1beta") and base.rstrip("/").endswith("/v1"):
        base = base.rstrip("/").removesuffix("/v1")
    url = f"{base}{endpoint}"
    headers = {
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
    }
    if config.extra_headers:
        headers.update(config.extra_headers)
    # The resolved credential wins over an accidental -H with the same name.
    headers[config.auth_header] = config.auth_value

    if streaming:
        return _streaming_request(url, headers, body, config.timeout)
    return _standard_request(url, headers, body, config.timeout)


def _standard_request(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout: float,
) -> tuple[int, Any, None]:
    raw = _get_client().post(
        url,
        json=body,
        headers=headers,
        timeout=timeout,
        max_response_size=MAX_RESPONSE_BYTES,
    )
    assert isinstance(raw, Response)
    try:
        data = raw.json()
    except Exception:
        data = raw.text
    return raw.status_code, data, None


def _streaming_request(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout: float,
) -> tuple[int, Any, list[dict[str, Any]]]:
    if "alt=sse" not in url:
        body["stream"] = True
    raw = _get_client().post(
        url, json=body, headers=headers, timeout=timeout, stream=True
    )
    assert isinstance(raw, StreamingResponse)

    events: list[dict[str, Any]] = []
    final_response: Any = None

    with raw:
        if raw.status_code != 200:
            try:
                full = b"".join(raw.iter_bytes())
                data = json.loads(full)
            except Exception:
                data = (
                    full.decode("utf-8", errors="replace")
                    if isinstance(full, bytes)
                    else str(full)
                )
            return raw.status_code, data, events

        for sse in EventSource(raw.iter_lines()):
            if sse.data == "[DONE]":
                events.append({"type": "[DONE]", "data": "[DONE]"})
                break

            # A bare `data:` line is a valid heartbeat, not a malformed payload.
            if not sse.data.strip():
                continue

            try:
                parsed = json.loads(sse.data)
            except json.JSONDecodeError:
                events.append(
                    {"type": sse.event, "data": sse.data, "_parse_error": True}
                )
                continue

            if not isinstance(parsed, dict):
                events.append(
                    {
                        "type": sse.event,
                        "data": parsed,
                        "_invalid_payload": True,
                    }
                )
                continue

            event_type = parsed.get("type", sse.event)
            events.append({"type": event_type, "data": parsed})

            if event_type in TERMINAL_EVENTS:
                final_response = parsed.get("response", parsed)

    return raw.status_code, final_response, events
