#!/usr/bin/env python3
"""Development stand-in for Slack's chat.postMessage Web API method.

Answers POST /api/chat.postMessage like Slack does, checking the bot token,
the channel and the text, and records every request as one JSON line, so that
notifications sent by the services under test never reach the real Slack
channels, and can be checked afterwards. GET returns everything recorded so
far, as plain text.

Configured through the environment:
    ALERT_SINK_PORT   TCP port to listen on
    ALERT_SINK_LOG    JSON lines file to append to
The only bot token accepted is the slack-token credential that
alert-sink.service passes, read from $CREDENTIALS_DIRECTORY.
"""

import datetime
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

LOG = os.environ.get("ALERT_SINK_LOG", "/var/lib/alert-sink/requests.jsonl")
PORT = int(os.environ.get("ALERT_SINK_PORT", "8181"))
with open(os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "slack-token")) as f:
    TOKEN = f.read().strip()
METHOD = "/api/chat.postMessage"


class Handler(BaseHTTPRequestHandler):
    def _answer(self, status, content, content_type):
        body = content.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _payload(self, body, is_json):
        """The request's fields, read like Slack does: as JSON only when the
        Content-Type says so, as a form otherwise, whatever the body holds."""
        if not is_json:
            return dict(parse_qsl(body))
        try:
            payload = json.loads(body)
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    def _check(self, token, payload):
        """What Slack answers: errors still come with http code 200."""
        if urlsplit(self.path).path != METHOD:
            return 404, {"ok": False, "error": "unknown_method"}
        if not token:
            return 200, {"ok": False, "error": "not_authed"}
        if token != TOKEN:
            return 200, {"ok": False, "error": "invalid_auth"}
        if payload is None:
            return 200, {"ok": False, "error": "invalid_json"}
        # Slack wants strings there, not a list or an object
        if any(payload.get(key) is not None and not isinstance(payload[key], str)
               for key in ("channel", "text")):
            return 200, {"ok": False, "error": "invalid_arguments"}
        if not payload.get("channel"):
            return 200, {"ok": False, "error": "channel_not_found"}
        if not any(payload.get(key) for key in ("text", "blocks", "attachments")):
            return 200, {"ok": False, "error": "no_text"}
        return 200, {"ok": True, "channel": payload["channel"], "ts": "%.6f" % time.time()}

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace")
        is_json = self.headers.get_content_type() == "application/json"
        payload = self._payload(body, is_json)
        # Slack takes the token from the Authorization header, or from a form
        # field, never from a JSON body. It stays out of the log either way.
        token_field = payload.pop("token", None) if payload else None
        token = None if is_json else token_field
        authorization = self.headers.get("Authorization", "")
        if authorization.startswith("Bearer "):
            token = authorization.removeprefix("Bearer ")
        status, answer = self._check(token, payload)
        entry = {
            "time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "path": self.path,
            # The token is left out: answer tells whether it was the right one
            "headers": {k: v for k, v in self.headers.items() if k.lower() != "authorization"},
            "payload": payload,
            # The raw body only when it could not be decoded, to troubleshoot the sender
            "body": body if payload is None else None,
            "answer": answer,
        }
        with open(LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._answer(status, json.dumps(answer), "application/json; charset=utf-8")

    def do_GET(self):
        # Every request recorded so far
        try:
            with open(LOG, encoding="utf-8") as log:
                content = log.read()
        except FileNotFoundError:
            content = ""
        self._answer(200, content, "text/plain; charset=utf-8")

    # Without the library's own timestamp, the journal adds one
    def log_message(self, format, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), format % args))


def main():
    server = ThreadingHTTPServer(("", PORT), Handler)
    sys.stderr.write("alert-sink listening on port %d, recording to %s\n" % (PORT, LOG))
    server.serve_forever()


if __name__ == "__main__":
    main()
