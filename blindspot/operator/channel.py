"""How the operator console reaches a running session: a socket on this computer only.

The session listens on 127.0.0.1 at a port the system picks. Port and a random token are in the
session file, which is new for each session and removed at its end. Whoever can read that file
can act as the operator, so the agent must not be able to. On Linux and macOS only its owner may
read it. On Windows it gets the rights of its folder.

The session first says "ready" or "busy". One connection then carries one request and one answer,
each a line of JSON. The time and the size of
a request and the number of connections are limited, so a client can only hold up other clients.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import secrets
import socket
import socketserver
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from blindspot.operator.desk import OperatorDesk

HOST = "127.0.0.1"
REQUEST_BYTES = 8192
REQUEST_S = 5.0  # for the whole request to arrive
WAIT_S = 20.0  # for a running call to end
ANSWER_S = 30.0  # what the console waits; longer than the two above together
CONNECTIONS = 8
_READY, _BUSY = b"ready\n", b"busy\n"
_ANSWER_BYTES = 4_000_000


class ChannelError(RuntimeError):
    """The session cannot be reached, or gave no usable answer."""


def default_session_file(log_path: str | Path) -> Path:
    path = Path(log_path)
    return path.with_name(path.name + ".operator")


def _read_line(connection: socket.socket, limit: int, seconds: float) -> bytes:
    """One line, or an error if it is too long, too slow or not finished."""
    until = time.monotonic() + seconds
    data = bytearray()
    while not data.endswith(b"\n"):
        left = until - time.monotonic()
        if left <= 0:
            raise TimeoutError("too slow")
        connection.settimeout(left)
        part = connection.recv(min(65536, limit + 1 - len(data)))
        if not part:
            raise ValueError("the line was not finished")
        data += part
        if len(data) > limit:
            raise ValueError("too long")
    return bytes(data)


def _object(line: bytes) -> dict[str, Any]:
    try:
        value = json.loads(line.decode("utf-8"))
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False  # a slow client must not hold up the end of the session
    allow_reuse_address = False

    def __init__(self, desk: OperatorDesk, token: str) -> None:
        self.desk = desk
        self.token = token.encode("ascii")
        self.slots = threading.BoundedSemaphore(CONNECTIONS)
        self._stranger_seen = threading.Lock()
        super().__init__((HOST, 0), _Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            with contextlib.suppress(OSError):
                request.settimeout(1.0)
                request.sendall(_BUSY)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a broken connection concerns only that client

    def stranger(self) -> None:
        """Logged once per session, or a stranger could fill the log."""
        if self._stranger_seen.acquire(blocking=False):
            self.desk.stranger()


class _Handler(socketserver.BaseRequestHandler):
    server: _Server

    def handle(self) -> None:
        try:
            self.request.settimeout(REQUEST_S)
            self.request.sendall(_READY)
            request = _object(_read_line(self.request, REQUEST_BYTES, REQUEST_S))
        except (OSError, ValueError):
            return
        token = request.pop("token", None)
        given = token.encode("utf-8", "replace") if isinstance(token, str) else b""
        if not hmac.compare_digest(given, self.server.token):
            self.server.stranger()
            return
        answer = self.server.desk.do(request, WAIT_S)
        self.request.settimeout(REQUEST_S)
        self.request.sendall(json.dumps(answer, ensure_ascii=True).encode("ascii") + b"\n")


class OperatorChannel:
    """Open while the session runs. Use as a context manager, or `close()` it."""

    def __init__(self, desk: OperatorDesk, session_file: str | Path) -> None:
        self.session_file = Path(session_file)
        token = secrets.token_urlsafe(32)  # for security, so not from `get_rng`
        self._server = _Server(desk, token)
        self._closed = False
        try:
            self._text = json.dumps({"port": self._server.server_address[1], "token": token})
            # One left over from a crash is of no use to anybody: the log has one writer.
            self.session_file.unlink(missing_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            with open(os.open(self.session_file, flags, 0o600), "w", encoding="ascii") as file:
                file.write(self._text)
        except BaseException:
            self._server.server_close()
            raise
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._server.shutdown()
        self._server.server_close()
        with contextlib.suppress(OSError):
            if self.session_file.read_text(encoding="ascii") == self._text:
                self.session_file.unlink()

    def __enter__(self) -> OperatorChannel:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def ask(session_file: str | Path, request: Mapping[str, Any]) -> dict[str, Any]:
    """Send one request to the session. Raises `ChannelError`, whose text has no token in it."""
    try:
        session = _object(Path(session_file).read_bytes())
        port, token = session["port"], session["token"]
        if type(port) is not int or not 0 < port < 65536 or not isinstance(token, str):
            raise ValueError
    except FileNotFoundError:
        raise ChannelError(f"no running session: there is no {session_file}") from None
    except (OSError, ValueError, KeyError):
        raise ChannelError(f"{session_file} is not a session file that can be read") from None
    line = json.dumps({**request, "token": token}).encode("ascii") + b"\n"
    if len(line) > REQUEST_BYTES:
        raise ChannelError("the request is too long")
    try:
        with socket.create_connection((HOST, port), timeout=REQUEST_S) as connection:
            greeting = _read_line(connection, 100, REQUEST_S)
            if greeting == _BUSY:
                raise ChannelError(
                    "nothing was done: other programs are using all connections to the session; "
                    "try again"
                )
            if greeting != _READY:
                raise ValueError("not a session")
            connection.sendall(line)
            return _object(_read_line(connection, _ANSWER_BYTES, ANSWER_S))
    except ConnectionRefusedError:
        raise ChannelError("the session is no longer running") from None
    except (OSError, ValueError) as exc:
        raise ChannelError(
            f"no answer from the session ({type(exc).__name__}). Look at the status before you "
            "go on: the request may or may not have been carried out"
        ) from None
