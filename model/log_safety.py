"""Keep DevTools websocket URLs out of the log.

A URL like ws://127.0.0.1:<port>/devtools/browser/<id> lets any process on the machine drive that
browser, with its cookies and sessions. Playwright puts it in some of its errors, and Chrome writes
the path part to DevToolsActivePort. The filter keeps the host, port and kind, and hides the id.
"""
import logging
import re

_DEVTOOLS_ID = re.compile(r"(/devtools/[A-Za-z_]+/)[^\s'\"<>()\[\]{},;]+")


def mask_devtools_urls(text: str) -> str:
    """`text` with the id of each /devtools/<kind>/<id> path replaced by <hidden>."""
    return _DEVTOOLS_ID.sub(r"\1<hidden>", text)


class MaskDevtoolsUrls(logging.Filter):
    """A logger filter: formats the record's message once and masks DevTools ids in it."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        masked = mask_devtools_urls(message)
        if masked != message:
            record.msg, record.args = masked, None
        return True
