"""Coverage pins for the sidecar HTTP body-read refusal paths (issue #2283)."""

from __future__ import annotations

import io
from typing import Any

import pytest

from continuum.serve.server import MAX_SIDECAR_BODY_BYTES, SidecarHTTP, SidecarServer


class _FakeHeaders:
    """Minimal email-message stand-in: only ``get`` is consulted."""

    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get(self, key: str, default: str | None = None) -> str | None:
        return self._values.get(key, default)


@pytest.fixture()
def handler_class() -> Any:
    """The per-instance Handler class, captured from a port-0 SidecarHTTP."""
    sidecar = SidecarServer(database=":memory:")
    http = SidecarHTTP(sidecar, port=0)
    try:
        yield http.httpd.RequestHandlerClass
    finally:
        http.httpd.server_close()
        sidecar.close()


def _make_handler(handler_class: Any, headers: dict[str, str], body: bytes) -> Any:
    handler = handler_class.__new__(handler_class)
    handler.headers = _FakeHeaders(headers)
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.close_connection = False
    return handler


def _read_bounded(
    handler_class: Any, headers: dict[str, str], body: bytes
) -> tuple[Any, list[tuple[int, dict[str, Any]]]]:
    handler = _make_handler(handler_class, headers, body)
    captured: list[tuple[int, dict[str, Any]]] = []
    object.__setattr__(handler, "_json", lambda code, payload: captured.append((code, payload)))
    result = handler._read_body_bounded()
    return result, captured


def test_read_body_bounded_returns_the_full_body(handler_class: Any) -> None:
    result, captured = _read_bounded(handler_class, {"Content-Length": "3"}, b"abc")
    assert result == b"abc"
    assert captured == []


def test_read_body_bounded_incomplete_body_refuses_408_and_closes(handler_class: Any) -> None:
    """A body shorter than Content-Length is refused, never half-consumed (#2283)."""
    result, captured = _read_bounded(handler_class, {"Content-Length": "10"}, b"abc")
    assert result is None
    assert captured == [(408, {"error": "request body incomplete: 3 of 10 bytes"})]
    # The refusal path sets close_connection so an unread remainder cannot
    # smuggle the next request line.
    handler = _make_handler(handler_class, {"Content-Length": "10"}, b"abc")
    object.__setattr__(handler, "_json", lambda code, payload: None)
    handler._read_body_bounded()
    assert handler.close_connection is True


def test_read_body_bounded_zero_length_is_the_empty_object(handler_class: Any) -> None:
    result, captured = _read_bounded(handler_class, {"Content-Length": "0"}, b"")
    assert result == b"{}"
    assert captured == []


def test_read_body_bounded_missing_length_is_the_empty_object(handler_class: Any) -> None:
    result, captured = _read_bounded(handler_class, {}, b"")
    assert result == b"{}"
    assert captured == []


def test_read_body_bounded_malformed_length_refuses_400(handler_class: Any) -> None:
    result, captured = _read_bounded(handler_class, {"Content-Length": "abc"}, b"")
    assert result is None
    assert captured == [(400, {"error": "invalid Content-Length: 'abc'"})]


def test_read_body_bounded_over_limit_refuses_413(handler_class: Any) -> None:
    result, captured = _read_bounded(
        handler_class,
        {"Content-Length": str(MAX_SIDECAR_BODY_BYTES + 1)},
        b"abc",
    )
    assert result is None
    assert captured == [
        (
            413,
            {"error": f"request body exceeds {MAX_SIDECAR_BODY_BYTES} bytes"},
        )
    ]


def test_read_body_bounded_refuses_chunked_encoding(handler_class: Any) -> None:
    result, captured = _read_bounded(handler_class, {"Transfer-Encoding": "chunked"}, b"0\r\n\r\n")
    assert result is None
    assert captured == [(400, {"error": "chunked Transfer-Encoding is not supported"})]
