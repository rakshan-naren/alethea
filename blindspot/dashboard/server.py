"""HTTP server for the dashboard, on 127.0.0.1 and nowhere else.

Any web page open in the user's browser can send requests to this address, so
the server also checks the Host header (against DNS rebinding) and refuses
POSTs that another site started.
"""

from __future__ import annotations

import os
import socket
import sys
import time
import traceback
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from urllib.parse import parse_qs

from blindspot.dashboard import pages
from blindspot.dashboard.session import BACKENDS, FAULTS, STEPS, DashboardError, Session
from blindspot.dashboard.suite import SuiteRunner

HOST = "127.0.0.1"
MAX_BODY_BYTES = 4096
BODY_TIMEOUT_S = 10.0  # for a whole body, however slowly it arrives

# After an answer, unread input is thrown away up to these limits. Closing a socket
# with unread input resets the connection, and the client may then lose the answer.
MAX_DISCARD_BYTES = 1_000_000
DISCARD_TIMEOUT_S = 2.0

_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}


class _BadRequest(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let a second program share the port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, session: Session, suite: SuiteRunner, port: int = 0) -> None:
        self.session = session
        self.suite = suite
        try:
            super().__init__((HOST, port), _Handler)
        except (OSError, OverflowError) as exc:
            raise DashboardError(
                f"cannot listen on {HOST}:{port} ({exc}). Is another dashboard running? "
                "Choose another port with --port, or use --port 0 for any free one."
            ) from exc

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        TCPServer.server_bind(self)  # HTTPServer's version also looks up the host name
        self.server_name = HOST
        self.server_port = self.server_address[1]

    def shutdown_request(self, request: socket.socket) -> None:
        """End a connection, whatever the answer was, without resetting it."""
        deadline = time.monotonic() + DISCARD_TIMEOUT_S
        left = MAX_DISCARD_BYTES
        try:
            request.shutdown(socket.SHUT_WR)
            while left > 0 and (seconds := deadline - time.monotonic()) > 0:
                request.settimeout(seconds)
                data = request.recv(min(left, 65_536))
                if not data:  # the client has closed its side
                    break
                left -= len(data)
        except OSError:  # includes a timeout
            pass
        self.close_request(request)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.server_port}/"

    def close(self) -> None:
        """Release the port, kill a running test suite and disconnect the robots."""
        self.server_close()
        self.suite.close()
        with self.session.lock:
            self.session.close()


class _Handler(BaseHTTPRequestHandler):
    server: DashboardServer
    server_version = "BlindSpot"
    sys_version = ""
    timeout = 10  # seconds a slow client may keep a thread waiting

    def log_message(self, format: str, *args: object) -> None:
        pass

    # -- requests -------------------------------------------------------------------

    def do_GET(self) -> None:
        self._answer(self._get)

    def do_POST(self) -> None:
        self._answer(self._post)

    def _answer(self, handle: Callable[[], None]) -> None:
        try:
            self._check_origin()
            handle()
        except _BadRequest as exc:
            self._send(exc.status, f"{exc}\n", "text/plain")
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            self._send(500, f"internal error: {type(exc).__name__}\n", "text/plain")

    def _check_origin(self) -> None:
        hosts = {f"{name}:{self.server.server_port}" for name in (HOST, "localhost")}
        given = self.headers.get_all("Host") or []
        if len(given) != 1 or given[0].lower() not in hosts:
            raise _BadRequest(403, "wrong Host header: use the address the dashboard printed")
        if self.command == "GET":
            return
        origin = self.headers.get("Origin")  # browsers always send it with a POST
        if origin is not None and origin.lower() != f"http://{given[0].lower()}":
            raise _BadRequest(403, "refused: the request came from another site")
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            raise _BadRequest(403, "refused: the request came from another site")

    def _get(self) -> None:
        path = self.path.partition("?")[0]
        session = self.server.session
        if path == "/style.css":
            self._send(200, pages.STYLE, "text/css")
            return
        if path == "/tests":  # does not need the robots, so does not wait for them
            self._send(200, pages.tests(self.server.suite.snapshot()))
            return
        views: dict[str, Callable[[], str]] = {
            "/": lambda: pages.overview(session),
            "/live": lambda: pages.live(session),
            "/console": lambda: pages.console(session),
            "/faults": lambda: pages.faults(session.faults),
            "/piper": lambda: pages.piper(session),
        }
        if path not in views:
            raise _BadRequest(404, "no such page")
        with session.lock:
            text = views[path]()
        self._send(200, text)

    def _post(self) -> None:
        form = self._form()
        session = self.server.session

        def choice(name: str, allowed: tuple[str, ...]) -> str:
            value = form.get(name, "")
            if value not in allowed:
                raise _BadRequest(400, f"{name} must be one of: {', '.join(allowed)}")
            return value

        path = self.path
        if path == "/tests/run":
            self.server.suite.start()  # does nothing if a run is in progress
            self._redirect("/tests")
            return
        with session.lock:
            if path == "/select":
                session.selected = choice("backend", BACKENDS)
                back = "/"
            elif path == "/console/run":
                session.consoles[session.selected].run(choice("step", STEPS))
                back = "/console"
            elif path == "/piper/run":
                session.consoles["piper"].run(choice("step", STEPS))
                back = "/piper"
            elif path == "/piper/no-hardware":
                session.try_without_mock()
                back = "/piper"
            elif path == "/faults/switch":
                session.faults.switch(choice("fault", FAULTS), choice("on", ("0", "1")) == "1")
                back = "/faults"
            elif path == "/faults/trials":
                session.faults.run_trials(moving=choice("mode", ("hold", "move")) == "move")
                back = "/faults"
            elif path == "/faults/reset":
                session.faults.reset()
                back = "/faults"
            else:
                raise _BadRequest(404, "no such action")
        self._redirect(back)

    def _form(self) -> dict[str, str]:
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()) or "Transfer-Encoding" in self.headers:
            raise _BadRequest(411, "a Content-Length is required")
        if len(length) > 9 or int(length) > MAX_BODY_BYTES:
            raise _BadRequest(413, f"the request is larger than {MAX_BODY_BYTES} bytes")
        body = self._body(int(length)).decode("utf-8", "replace")
        try:
            fields = parse_qs(body, keep_blank_values=True, max_num_fields=10)
        except ValueError:
            raise _BadRequest(400, "too many form fields") from None
        if any(len(values) != 1 for values in fields.values()):
            raise _BadRequest(400, "a form field was given twice")
        return {name: values[0] for name, values in fields.items()}

    def _body(self, length: int) -> bytes:
        """The whole body. A request that was cut short must not be acted on."""
        deadline = time.monotonic() + BODY_TIMEOUT_S
        body = b""
        while len(body) < length:
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError("the body did not arrive in time")
            self.connection.settimeout(seconds)
            data = self.rfile.read1(length - len(body))
            if not data:
                raise _BadRequest(400, "the request ended before its Content-Length")
            body += data
        self.connection.settimeout(self.timeout)
        return body

    # -- answers ----------------------------------------------------------------------

    def _send(self, status: int, text: str, kind: str = "text/html") -> None:
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in _HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, path: str) -> None:
        self.send_response(303)
        self.send_header("Location", path)
        self.send_header("Content-Length", "0")
        for name, value in _HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
