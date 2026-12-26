"""The dashboard's HTTP side: loopback only, no foreign requests, safe shutdown."""

import http.client
import socket
import threading
import time
from pathlib import Path

import pytest

from blindspot.core.contract import load_contract
from blindspot.dashboard import __main__ as cli
from blindspot.dashboard import server as server_module
from blindspot.dashboard.server import MAX_BODY_BYTES, DashboardServer
from blindspot.dashboard.session import DashboardError, Session
from blindspot.dashboard.suite import SuiteRunner

CONTRACT = load_contract(Path(__file__).parent.parent / "contracts" / "place_samples.yaml")
PAGES = ("/", "/live", "/console", "/faults", "/piper", "/tests")


class FakeSuite(SuiteRunner):
    """Counts starts, and runs nothing."""

    starts = 0

    def start(self):
        self.starts += 1
        return True


@pytest.fixture(scope="module")
def server():
    server = DashboardServer(Session(CONTRACT), FakeSuite())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.close()


def ask(server, method, path, body=None, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    try:
        names = {name.replace("_", "-"): value for name, value in headers.items()}
        if body is not None:
            names.setdefault("Content-Type", "application/x-www-form-urlencoded")
        connection.request(method, path, body, names)
        answer = connection.getresponse()
        return answer.status, dict(answer.getheaders()), answer.read().decode()
    finally:
        connection.close()


def test_bound_to_loopback_only(server):
    assert server.socket.getsockname()[0] == "127.0.0.1"
    addresses = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None)}
    for address in addresses - {"127.0.0.1", "::1"}:
        with pytest.raises(OSError):
            socket.create_connection((address, server.server_port), timeout=0.5).close()


def test_there_is_no_host_option(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--host", "0.0.0.0"])
    assert "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.parametrize("path", PAGES)
def test_pages_load_nothing_from_elsewhere(server, path):
    status, headers, text = ask(server, "GET", path)
    assert status == 200
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "http://" not in text and "https://" not in text and "<script" not in text


def test_foreign_host_header_refused(server):
    for host in ("evil.example", f"evil.example:{server.server_port}", "127.0.0.1:1"):
        assert ask(server, "GET", "/", Host=host)[0] == 403
        assert ask(server, "POST", "/tests/run", "", Host=host)[0] == 403
    assert ask(server, "GET", "/", Host=f"localhost:{server.server_port}")[0] == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:1"},
        {"Sec_Fetch_Site": "cross-site"},
        {"Sec_Fetch_Site": "same-site"},
    ],
)
def test_cross_site_post_does_nothing(server, headers):
    count = len(server.session.consoles["piper"].history)
    assert ask(server, "POST", "/piper/run", "step=valid", **headers)[0] == 403
    assert len(server.session.consoles["piper"].history) == count


def test_post_runs_the_command_and_redirects(server):
    own = f"http://127.0.0.1:{server.server_port}"
    status, headers, _ = ask(server, "POST", "/console/run", "step=outside", Origin=own)
    assert (status, headers["Location"]) == (303, "/console")
    assert "outside the contract workspace" in ask(server, "GET", "/console")[2]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/console/run", "step=dance"),
        ("/console/run", ""),
        ("/console/run", "step=valid&step=valid"),
        ("/select", "backend=real"),
        ("/faults/switch", "fault=drift"),
        ("/faults/switch", "fault=witness_noise&on=1"),
        ("/faults/trials", "mode=%00"),
    ],
)
def test_bad_forms_refused(server, path, body):
    assert ask(server, "POST", path, body)[0] == 400


def test_unknown_paths(server):
    assert ask(server, "GET", "/../CLAUDE.md")[0] == 404
    assert ask(server, "POST", "/nothing", "")[0] == 404
    assert ask(server, "GET", "/console/run")[0] == 404


def test_body_limits(server):
    assert ask(server, "POST", "/select", Content_Length=str(MAX_BODY_BYTES + 1))[0] == 413
    assert ask(server, "POST", "/select", Content_Length="9" * 5000)[0] == 413
    assert ask(server, "POST", "/select", Content_Length="-1")[0] == 411


def raw(server, head, *pieces, pause=0.05, end=False, sent=None):
    """Send bytes piece by piece, then return everything that comes back.

    `sent` collects the pieces that could be sent.
    """
    host = f"Host: 127.0.0.1:{server.server_port}"
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=10) as client:
        client.sendall("\r\n".join([head.replace("HOST", host), "", ""]).encode())
        for piece in pieces:
            time.sleep(pause)
            client.sendall(piece)
            if sent is not None:
                sent.append(piece)
        time.sleep(pause)
        if end:
            client.shutdown(socket.SHUT_WR)
        answer = b""
        while data := client.recv(65_536):
            answer += data
        return answer.decode()


@pytest.mark.parametrize(
    ("head", "status"),
    [
        ("POST /select HTTP/1.1\r\nHost: evil.example\r\nContent-Length: 20000", 403),
        ("POST /select HTTP/1.1\r\nHOST\r\nOrigin: null\r\nContent-Length: 20000", 403),
        ("POST /select HTTP/1.1\r\nHOST\r\nContent-Length: 20000", 413),
        ("POST /select HTTP/1.1\r\nHOST\r\nTransfer-Encoding: chunked", 411),
        ("GET /nothing HTTP/1.1\r\nHOST\r\nContent-Length: 20000", 404),
        ("PUT /select HTTP/1.1\r\nHOST\r\nContent-Length: 20000", 501),
    ],
)
def test_refusal_arrives_although_the_body_was_not_read(server, head, status):
    """The body arrives after the refusal. Closing at once would reset the connection."""
    answer = raw(server, head, b"x" * 10_000, b"x" * 10_000)
    assert f" {status} " in answer.splitlines()[0]


def test_request_cut_short_is_not_acted_on(server):
    count = len(server.session.consoles["piper"].history)
    head = "POST /piper/run HTTP/1.1\r\nHOST\r\nContent-Length: 100"
    assert " 400 " in raw(server, head, b"step=valid", end=True).splitlines()[0]
    assert len(server.session.consoles["piper"].history) == count


def test_slow_or_endless_body_is_cut_off(server, monkeypatch):
    monkeypatch.setattr(server_module, "BODY_TIMEOUT_S", 0.3)
    monkeypatch.setattr(server_module, "DISCARD_TIMEOUT_S", 0.3)
    monkeypatch.setattr(server_module, "MAX_DISCARD_BYTES", 5_000)
    count = len(server.session.consoles["piper"].history)
    for length, piece in ((3000, b"x"), (900_000_000, b"x" * 4000)):
        head = f"POST /piper/run HTTP/1.1\r\nHOST\r\nContent-Length: {length}"
        sent = []
        with pytest.raises(ConnectionError):
            raw(server, head, *[piece] * 1000, sent=sent)
        assert len(sent) < 1000  # cut off long before the client was done
    assert len(server.session.consoles["piper"].history) == count


def test_reading_a_page_never_changes_anything(server):
    before = len(server.session.fake.calls), len(server.session.faults.samples)
    for path in PAGES:
        ask(server, "GET", path)
    assert (len(server.session.fake.calls), len(server.session.faults.samples)) == before
    assert server.suite.starts == 0


def test_tests_page_does_not_wait_for_the_robots(server):
    with server.session.lock:
        assert ask(server, "GET", "/tests")[0] == 200


def test_concurrent_commands_are_all_recorded(server):
    console = server.session.consoles["sim"]
    start = console.run("valid").number
    threads = [
        threading.Thread(target=ask, args=(server, "POST", "/console/run", "step=valid"))
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert console.history[-1].number == start + 8


def test_port_in_use_is_explained(server, capsys):
    with pytest.raises(DashboardError, match="--port"):
        DashboardServer(server.session, server.suite, server.server_port)
    with pytest.raises(DashboardError):
        DashboardServer(server.session, server.suite, 99_999)


def test_bad_contract_is_explained(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    for text in ("task: [", "task: x"):
        bad.write_text(text)
        assert cli.main(["--port", "0", "--contract", str(bad)]) == 2
        assert "error: " in capsys.readouterr().err


def test_close_releases_everything():
    server = DashboardServer(Session(CONTRACT), FakeSuite())
    port = server.server_port
    server.close()
    assert not server.session.robot("piper").is_connected
    deadline = time.monotonic() + 60
    while True:
        try:
            again = DashboardServer(Session(CONTRACT), FakeSuite(), port)
            break
        except DashboardError:
            assert time.monotonic() < deadline
            time.sleep(0.1)
    again.close()
