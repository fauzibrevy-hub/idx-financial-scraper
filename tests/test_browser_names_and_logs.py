"""model/fetch_idx.py: Brave and Edge count as browsers for the profile lock, and a DevTools
websocket URL never reaches the log.

No network and no browser: the lock test runs a copy of `sleep` named like the browser, and the log
test runs main() with a stand-in for Playwright whose connect fails with a websocket URL in it.

    python3 -m unittest discover -s tests -v
"""
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "model"))

import fetch_idx  # noqa: E402

GOOGLE_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
BROWSER_ID = "0123abcd-4567-89ef-0123-456789abcdef"

BRAVE_AND_EDGE = [
    "Brave Browser", "Brave Browser Beta", "Brave Browser Nightly", "brave", "brave-browser",
    "brave-browser-stable", "brave-browser-beta", "brave-browser-nightly", "brave.exe",
    "Microsoft Edge", "Microsoft Edge Beta", "Microsoft Edge Dev", "Microsoft Edge Canary",
    "microsoft-edge", "microsoft-edge-stable", "microsoft-edge-beta", "microsoft-edge-dev", "msedge",
    "msedge.exe",
]


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="names-logs-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)


class BrowserNamesTest(TempDirTest):
    def test_brave_and_edge_are_browsers_whatever_chrome_path_says(self):
        for name in BRAVE_AND_EDGE:
            with self.subTest(name=name):
                self.assertTrue(fetch_idx._is_chrome_program(name, chrome_path=GOOGLE_CHROME))
                self.assertTrue(fetch_idx._is_chrome_program(name))

    def test_their_helpers_are_not(self):
        for name in ("Brave Browser Helper", "Brave Browser Helper (Renderer)", "Microsoft Edge Helper (GPU)"):
            with self.subTest(name=name):
                self.assertFalse(fetch_idx._is_chrome_program(name, chrome_path=GOOGLE_CHROME))

    def test_a_live_brave_holding_the_profile_lock_is_not_taken_for_stale(self):
        """--chrome-path names Google Chrome, but the scraper's profile is in use by a live Brave:
        the lock stays and the start stops with an error, instead of a second browser on that profile."""
        for program in ("Brave Browser", "Microsoft Edge"):
            with self.subTest(program=program):
                binary = self.tmp / program
                shutil.copy("/bin/sleep", binary)
                proc = subprocess.Popen([str(binary), "60"])
                self.addCleanup(proc.wait)
                self.addCleanup(proc.kill)
                profile = self.tmp / ("profile-" + program.replace(" ", "-"))
                profile.mkdir()
                lock = profile / "SingletonLock"
                os.symlink("%s-%d" % (socket.gethostname(), proc.pid), lock)
                deadline = time.monotonic() + 5  # until ps shows the copy's own name
                while time.monotonic() < deadline and program not in subprocess.run(
                        ["/bin/ps", "-o", "comm=", "-p", str(proc.pid)], capture_output=True, text=True).stdout:
                    time.sleep(0.05)
                with self.assertRaises(fetch_idx.ChromeStartError) as ctx:
                    fetch_idx.remove_stale_singleton(profile, chrome_path=GOOGLE_CHROME)
                self.assertIn(str(proc.pid), str(ctx.exception))
                self.assertTrue(os.path.lexists(lock), "a live browser's profile lock was deleted")


class DevtoolsUrlInLogsTest(TempDirTest):
    def test_the_module_logger_masks_devtools_urls(self):
        cases = [
            "ws://127.0.0.1:9222/devtools/browser/%s" % BROWSER_ID,
            "ws://localhost:41234/devtools/page/%s" % BROWSER_ID.replace("-", "").upper(),
            "connect ECONNREFUSED ws://127.0.0.1:5/devtools/browser/%s)" % BROWSER_ID,
            "DevToolsActivePort: 41234\n/devtools/browser/%s" % BROWSER_ID,
        ]
        for message in cases:
            with self.subTest(message=message):
                with self.assertLogs(fetch_idx.logger, logging.INFO) as logs:
                    fetch_idx.logger.error("Could not connect: %s", message)
                text = "\n".join(logs.output)
                self.assertNotIn(BROWSER_ID, text)
                self.assertNotIn(BROWSER_ID.replace("-", "").upper(), text)
                self.assertRegex(text, r"/devtools/(browser|page)/<hidden>")
                self.assertNotRegex(text, r"<hidden>[A-Za-z0-9-]")  # the whole id, not a part

    def test_other_messages_are_left_as_they_are(self):
        with self.assertLogs(fetch_idx.logger, logging.INFO) as logs:
            fetch_idx.logger.info("Saved %s [%s %s] to %s", "UNTR", "FY", 2025, "/tmp/x/devtools.txt")
        self.assertEqual(logs.output, ["INFO:fetch_idx:Saved UNTR [FY 2025] to /tmp/x/devtools.txt"])

    def test_a_failed_connect_never_logs_the_browser_websocket_url(self):
        """main() with Playwright's connect failing like it does when the browser goes away: the error
        names the websocket URL. The log keeps the port and the reason, not the browser's id."""
        (self.tmp / "watchlist.csv").write_text("ticker\nUNTR\n")
        args = ["--data-dir", str(self.tmp / "data"), "--watchlist", str(self.tmp / "watchlist.csv"),
                "--start-year", "2025", "--end-year", "2025", "--periods", "FY", "--port", "45679",
                "--chrome-path", str(self.tmp / "no-browser")]
        code = textwrap.dedent("""\
            import sys
            sys.path.insert(0, %r)
            import fetch_idx

            class Chromium:
                def connect_over_cdp(self, endpoint):
                    raise fetch_idx.PlaywrightError(
                        "BrowserType.connect_over_cdp: WebSocket error: "
                        "ws://127.0.0.1:45679/devtools/browser/%s 400 Bad Request\\n"
                        "Call log:\\n  - <ws connecting> ws://127.0.0.1:45679/devtools/browser/%s")

            class Playwright:
                chromium = Chromium()
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            class Started:  # what the browser start returns, without a browser
                port = 45679
                proc = None

            def no_browser_start(*a, **k):
                return Started()

            def nothing_to_stop(*a, **k):
                return None

            fetch_idx.sync_playwright = Playwright
            fetch_idx.ensure_chrome_running = no_browser_start
            fetch_idx.stop_chrome = nothing_to_stop
            sys.argv = ["fetch_idx.py"] + %r
            fetch_idx.main()
            """) % (str(REPO / "model"), BROWSER_ID, BROWSER_ID, args)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("Could not connect to Chrome on debug port 45679", out)
        self.assertIn("/devtools/browser/<hidden>", out)
        self.assertNotIn(BROWSER_ID, out)


if __name__ == "__main__":
    unittest.main()
