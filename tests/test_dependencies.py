"""The Playwright pin in requirements.txt, and the installed Playwright against it.

fetch_idx._cancel_playwright_calls() finds the sync API's in-flight calls by a private task marker,
`__pw_stack__`. Playwright 1.65 renamed it, so a TERM during a browser call no longer ends the run
(the real-browser TERM tests fail on 1.65.x). Until that code follows the rename, Playwright stays
below 1.65.

    python3 -m unittest discover -s tests -v
"""
import importlib.metadata
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PIN = "playwright>=1.63,<1.65"
LOWEST, BELOW = (1, 63), (1, 65)


def requirement_lines():
    lines = []
    for raw in (REPO / "requirements.txt").read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            lines.append(line)
    return lines


class DependencyTest(unittest.TestCase):
    def test_playwright_is_pinned_below_1_65(self):
        playwright = [l for l in requirement_lines() if re.match(r"playwright\b", l, re.IGNORECASE)]
        self.assertEqual(playwright, [PIN])

    def test_the_installed_playwright_is_inside_the_pin(self):
        try:
            version = importlib.metadata.version("playwright")
        except importlib.metadata.PackageNotFoundError:
            self.skipTest("playwright is not installed")
        parts = tuple(int(p) for p in re.findall(r"\d+", version)[:2])
        self.assertTrue(LOWEST <= parts < BELOW,
                        f"playwright {version} is installed; requirements.txt pins {PIN}. "
                        "On 1.65+ a TERM during a browser call does not end the run. "
                        "Run: pip install -r requirements.txt")


if __name__ == "__main__":
    unittest.main()
