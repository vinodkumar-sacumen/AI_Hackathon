"""Shared fixtures. `stub_llm` is a fake LLM server: free, offline, scripted."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class StubLLM:
    """Replays scripted replies in order and records every request it receives.

    A reply is (status, body) or (status, body, headers): body is a dict (sent as
    JSON) or a str (sent raw, to simulate broken non-JSON replies); headers is an
    optional dict of extra response headers, e.g. Retry-After. When the script is
    used up the stub answers 500, so an unexpected extra call makes the test fail loudly.
    """

    def __init__(self) -> None:
        self.replies: list[tuple[int, Any, dict[str, str]]] = []
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def script(self, *replies: tuple[Any, ...]) -> None:
        for reply in replies:
            status, body = reply[0], reply[1]
            headers = reply[2] if len(reply) > 2 else {}
            self.replies.append((status, body, headers))

    def _next(self, request: dict[str, Any]) -> tuple[int, Any, dict[str, str]]:
        with self._lock:
            self.requests.append(request)
            if not self.replies:
                return 500, {"error": "stub script exhausted"}, {}
            return self.replies.pop(0)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 (name fixed by http.server)
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length).decode("utf-8")
                try:
                    body: Any = json.loads(raw)
                except json.JSONDecodeError:
                    body = raw
                status, reply, extra = stub._next(
                    {
                        "path": self.path,
                        # Header names are case-insensitive in HTTP: store them lowercased.
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                data = (reply if isinstance(reply, str) else json.dumps(reply)).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in extra.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                pass  # keep test output quiet

        return Handler


@pytest.fixture
def stub_llm() -> Iterator[StubLLM]:
    stub = StubLLM()
    thread = threading.Thread(target=stub.server.serve_forever, daemon=True)
    thread.start()
    try:
        yield stub
    finally:
        stub.server.shutdown()
        stub.server.server_close()
