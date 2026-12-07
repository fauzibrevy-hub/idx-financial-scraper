"""Tests for model/backfill_cdp.py: which browser and which tab it drives.

No network and no browser. A guard refuses every outgoing connect, so no test can reach a real
browser (port 9222 is often another program's browser). The tab tests use a fake DevTools HTTP
endpoint and a fake CDP client.

    python3 -m unittest discover -s tests -v
"""
import asyncio
import contextlib
import http.server
import io
import json
import logging
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "model"))

import backfill_cdp  # noqa: E402

OWNERS_TAB = "OWNERSTAB0000000000000000000000A"
OWN_TAB = "OWNTAB000000000000000000000000B"


class RefuseConnects:
    """Patch socket connects to fail before anything leaves the process; record each target."""

    def __init__(self, allow_ports=()):
        self.allow_ports = set(allow_ports)
        self.refused = []

    @contextlib.contextmanager
    def active(self):
        real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
        guard = self

        def connect(sock, address):
            if isinstance(address, tuple) and len(address) >= 2 and address[1] in guard.allow_ports:
                return real_connect(sock, address)
            guard.refused.append(address)
            raise ConnectionRefusedError(f"test guard: no connect to {address!r}")

        def connect_ex(sock, address):
            if isinstance(address, tuple) and len(address) >= 2 and address[1] in guard.allow_ports:
                return real_connect_ex(sock, address)
            guard.refused.append(address)
            return 111

        with mock.patch.object(socket.socket, "connect", connect), \
                mock.patch.object(socket.socket, "connect_ex", connect_ex):
            yield self


class FakeDevTools:
    """/json/list shows one open page (the owner's tab); /json/new opens one; /json/close closes it."""

    def __init__(self):
        self.requests = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, body):
                data = json.dumps(body).encode() if not isinstance(body, bytes) else body
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def target(self, tid):
                return {"id": tid, "type": "page", "url": "about:blank", "title": tid,
                        "webSocketDebuggerUrl": "ws://127.0.0.1:%d/devtools/page/%s" % (fake.port, tid)}

            def handle_any(self):
                fake.requests.append((self.command, self.path))
                if self.path == "/json/list":
                    self.reply([self.target(OWNERS_TAB)])
                elif self.path.startswith("/json/new"):
                    self.reply(self.target(OWN_TAB))
                elif self.path.startswith("/json/close/"):
                    self.reply(b"Target is closing")
                else:
                    self.send_error(404)

            do_GET = do_PUT = handle_any

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self):
        return [p for _, p in self.requests]


class FakeCDP:
    """Stands in for backfill_cdp.CDP: records the websocket it was given and every call."""

    instances = []
    fail_on = None          # a CDP method that raises
    evaluate_result = '{"status": 404}'

    def __init__(self, ws_url):
        self.ws_url = ws_url
        self.calls = []
        FakeCDP.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def call(self, method, params=None):
        self.calls.append((method, params))
        if method == FakeCDP.fail_on:
            raise RuntimeError("CDP %s failed: test" % method)
        return {}

    async def evaluate(self, expression):
        self.calls.append(("Runtime.evaluate", None))
        return FakeCDP.evaluate_result


class BackfillTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="backfill-test-")).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.data = self.tmp / "data"
        self.data.mkdir()
        (self.data / "watchlist.csv").write_text("ticker\nUNTR\n")
        FakeCDP.instances = []
        FakeCDP.fail_on = None
        FakeCDP.evaluate_result = '{"status": 404}'

    def main(self, *args):
        """backfill_cdp.main() with these args, every connect refused; (exit code, stderr, guard)."""
        guard = RefuseConnects()
        err = io.StringIO()
        argv = ["backfill_cdp.py", "--data-dir", str(self.data), "--start-year", "2024", "--end-year", "2024",
                *args]
        code = 0
        with guard.active(), mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(err):
            try:
                backfill_cdp.main()
            except SystemExit as e:
                code = e.code
            except Exception as e:  # what the run raised after its connect was refused
                code = "raised %s: %s" % (type(e).__name__, e)
        return code, err.getvalue(), guard

    def have_all_periods(self, ticker="UNTR", year=2024):
        for _, tag in backfill_cdp.PERIODS:
            dest = self.data / "XBRL" / str(year) / tag / f"{ticker}_{year}_{tag}.xbrl"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("<xbrl/>")

    def run_against(self, devtools, *extra):
        args = mock.Mock(data_dir=self.data, watchlist=None, start_year=2024, end_year=2024, tickers=None,
                         port=devtools.port, force=False)
        for k, v in extra:
            setattr(args, k, v)
        guard = RefuseConnects(allow_ports={devtools.port})

        async def no_sleep(*_a, **_k):
            return None

        with guard.active(), mock.patch.object(backfill_cdp, "CDP", FakeCDP), \
                mock.patch.object(asyncio, "sleep", no_sleep):
            asyncio.run(backfill_cdp.run(args))
        return guard

    # --- which browser ------------------------------------------------------------------------

    def test_without_port_it_stops_with_a_usage_error_and_contacts_nothing(self):
        code, err, guard = self.main()
        self.assertEqual(guard.refused, [], "it tried to reach a browser nobody named")
        self.assertEqual(code, 2, err)
        self.assertIn("--port", err)

    def test_port_must_be_a_tcp_port(self):
        for value in ("0", "65536", "-1", "9222x", ""):
            with self.subTest(port=value):
                code, err, guard = self.main("--port", value)
                self.assertEqual(guard.refused, [])
                self.assertEqual(code, 2, err)
                self.assertIn("--port", err)

    def test_an_explicit_port_is_the_only_one_it_contacts(self):
        code, _, guard = self.main("--port", "45678")
        self.assertNotEqual(code, 0)  # refused by the guard: no browser there in a test
        self.assertTrue(guard.refused, "it never tried the port it was given")
        self.assertEqual({a[1] for a in guard.refused}, {45678})

    # --- which tab ----------------------------------------------------------------------------

    def test_it_opens_a_tab_of_its_own_and_never_drives_one_already_open(self):
        self.have_all_periods()
        devtools = FakeDevTools()
        self.addCleanup(devtools.close)
        self.run_against(devtools)
        self.assertEqual(len(FakeCDP.instances), 1)
        self.assertTrue(FakeCDP.instances[0].ws_url.endswith("/devtools/page/" + OWN_TAB),
                        "drove another tab: %s" % FakeCDP.instances[0].ws_url)
        self.assertIn(("PUT", "/json/new?about:blank"), devtools.requests)
        self.assertNotIn(OWNERS_TAB, " ".join(devtools.paths()))

    def test_it_closes_its_own_tab_at_the_end(self):
        self.have_all_periods()
        devtools = FakeDevTools()
        self.addCleanup(devtools.close)
        self.run_against(devtools)
        paths = devtools.paths()
        self.assertIn("/json/close/" + OWN_TAB, paths)
        self.assertLess(paths.index("/json/new?about:blank"), paths.index("/json/close/" + OWN_TAB))

    def test_it_closes_its_own_tab_when_the_run_fails(self):
        devtools = FakeDevTools()
        self.addCleanup(devtools.close)
        FakeCDP.fail_on = "Page.navigate"
        with self.assertRaises(RuntimeError):
            self.run_against(devtools)
        self.assertIn("/json/close/" + OWN_TAB, devtools.paths())

    # --- found on the way ---------------------------------------------------------------------

    def test_a_missing_filing_is_written_to_failed_downloads(self):
        devtools = FakeDevTools()
        self.addCleanup(devtools.close)
        FakeCDP.evaluate_result = '{"status": 404}'
        self.run_against(devtools)  # used to end in NameError: _csv
        rows = (self.data / "failed_downloads.csv").read_text().splitlines()
        self.assertEqual(len(rows), len(backfill_cdp.PERIODS))
        self.assertTrue(all(r.startswith("UNTR,2024,") for r in rows), rows)

    # --- logs ---------------------------------------------------------------------------------

    def test_a_devtools_websocket_url_is_never_logged(self):
        with self.assertLogs(backfill_cdp.logger, logging.INFO) as logs:
            backfill_cdp.logger.warning("CDP gone: ws://127.0.0.1:45678/devtools/page/%s", OWN_TAB)
        text = "\n".join(logs.output)
        self.assertNotIn(OWN_TAB, text)
        self.assertIn("ws://127.0.0.1:45678/devtools/page/<hidden>", text)
        self.assertNotRegex(text, r"<hidden>[A-Za-z0-9-]")


if __name__ == "__main__":
    unittest.main()
