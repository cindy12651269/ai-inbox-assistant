"""A small HubSpot on this machine, for tests: the five calls that `app.crm.hubspot` makes, as the
reference of API version 2026-09 describes them. It keeps what it is given in memory."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "made-up-token-for-tests-only"
SAID = "words-of-an-answer"  # in every error and in every object: it may reach no log


class HubSpotStandIn:
    def __init__(self) -> None:
        self.objects: dict[str, dict[str, dict]] = {"contacts": {}, "notes": {}, "tasks": {}}
        self.calls: list[tuple[str, str]] = []
        self.requests: list[tuple[str, dict, bytes]] = []
        # (method, path) -> what is answered instead, once each: a status, or "lost" (done, then the
        # connection is cut), or "drip" (bytes that never end), or a raw body of a 200.
        self.instead: dict[tuple[str, str], list] = {}
        self.headers: dict[str, str] = {}
        self.hidden_from_search: set[str] = set()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def add_contact(self, email: str, **properties) -> str:
        return self._create("contacts", {"properties": {"email": email, **properties}})[1]["id"]

    def _create(self, kind: str, body: dict) -> tuple[int, dict]:
        properties = body["properties"]
        if kind == "contacts" and any(
            c["properties"]["email"] == properties["email"] for c in self.objects[kind].values()
        ):
            return 409, {"status": "error", "message": f"Contact already exists. {SAID}"}
        made = {
            "id": str(len(self.requests) * 1000 + sum(map(len, self.objects.values())) + 1),
            "properties": {**properties, "note": SAID},
            "associations": body.get("associations", []),
        }
        self.objects[kind][made["id"]] = made
        return 201, made

    def _answer(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        kind, *rest = path.split("/")
        kept = self.objects[kind]
        if (method, rest) == ("POST", []):
            return self._create(kind, body)
        if (method, rest) == ("POST", ["batch", "read"]):
            assert body["idProperty"] == "email"
            [wanted] = [i["id"] for i in body["inputs"]]
            found = [c for c in kept.values() if c["properties"]["email"] == wanted]
            return (200 if found else 207), {"status": "COMPLETE", "results": found}
        if (method, rest) == ("POST", ["search"]):
            [[one]] = [g["filters"] for g in body["filterGroups"]]
            assert one["operator"] == "CONTAINS_TOKEN"
            found = [
                o
                for i, o in kept.items()
                if one["value"] in o["properties"][one["propertyName"]] and i not in self.hidden_from_search
            ]
            return 200, {"total": len(found), "results": found}
        if method == "PATCH" and rest and rest[0] in kept:
            kept[rest[0]]["properties"].update(body["properties"])
            return 200, kept[rest[0]]
        return 404, {"status": "error", "message": SAID}

    def _handler(stand_in):  # noqa: N805
        class Handler(BaseHTTPRequestHandler):
            def handle_call(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                assert self.path.startswith("/crm/objects/2026-09/")
                path = self.path.removeprefix("/crm/objects/2026-09/")
                key = (self.command, path)
                stand_in.calls.append(key)
                stand_in.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, raw))
                instead = stand_in.instead.get(key) or [None]
                what = instead.pop(0)
                if what == "drip":
                    try:
                        for byte in b"HTTP/1.1 200 OK\r\n" + b"x-slow: 1\r\n" * 50:
                            self.wfile.write(bytes([byte]))
                            self.wfile.flush()
                            time.sleep(0.1)
                    except OSError:
                        pass
                    return
                if isinstance(what, bytes):
                    return self.reply(200, what)
                if isinstance(what, int):
                    return self.reply(what, json.dumps({"message": SAID}).encode())
                if self.headers["Authorization"] != f"Bearer {TOKEN}":
                    return self.reply(401, b"{}")
                status, answer = stand_in._answer(self.command, path, json.loads(raw))
                if what == "lost":
                    self.connection.close()
                    return
                self.reply(status, json.dumps(answer).encode())

            do_GET = do_POST = do_PATCH = handle_call

            def reply(self, status, body):
                self.send_response(status)
                for name, value in stand_in.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        return Handler
