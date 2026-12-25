"""A loopback npm registry, so the real npm CLI can publish without a live registry.

Implements only what `release-tool npm` makes npm call: whoami, reading a package,
publishing a version and staging a version. Every write is recorded for assertions.
"""

import base64
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

TOKEN = "loopback-test-token"
STAGE_LIST_ROUTE = "/-/stage"
STAGE_ROUTE = "/-/stage/package/"
STAGE_ID = "11111111-2222-4333-8444-555555555555"


@dataclass(frozen=True)
class Upload:
    """One write request npm made."""

    staged: bool
    name: str
    version: str
    tag: str
    access: str
    tarball: bytes


@dataclass
class RegistryState:
    """What the registry holds and which writes reached it."""

    url: str = ""
    packages: dict[str, dict[str, Any]] = field(default_factory=dict)
    uploads: list[Upload] = field(default_factory=list)
    staged: list[dict[str, str]] = field(default_factory=list)
    # Every request line, accepted or not.
    requests: list[str] = field(default_factory=list)
    # Store the upload but answer 500: a publish that arrived although npm saw an error.
    fail_after_store: bool = False


class _Handler(BaseHTTPRequestHandler):
    state: RegistryState

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output free of request lines."""

    def _reply(self, status: int, body: object) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self) -> bool:
        if self.headers.get("authorization") == f"Bearer {TOKEN}":
            return True
        self._reply(401, {"error": "login required"})
        return False

    def _path(self) -> str:
        path = unquote(self.path.split("?", 1)[0])
        self.state.requests.append(f"{self.command} {path}")
        return path

    def do_GET(self) -> None:  # noqa: N802
        path = self._path()
        if path == "/-/whoami":
            if self._authorized():
                self._reply(200, {"username": "loopback"})
            return
        if path == STAGE_LIST_ROUTE:
            if self._authorized():
                (name,) = parse_qs(urlsplit(self.path).query)["package"]
                staged = [item for item in self.state.staged if item["packageName"] == name]
                self._reply(200, {"items": staged, "page": 0, "total": len(staged)})
            return
        package = self.state.packages.get(path.lstrip("/"))
        if package is None:
            self._reply(404, {"error": "not found"})
        else:
            self._reply(200, package)

    def do_PUT(self) -> None:  # noqa: N802
        self._receive(self._path().lstrip("/"), staged=False)

    def do_POST(self) -> None:  # noqa: N802
        path = self._path()
        if not path.startswith(STAGE_ROUTE):
            self._reply(404, {"error": "not found"})
            return
        self._receive(path.removeprefix(STAGE_ROUTE), staged=True)

    def _receive(self, name: str, *, staged: bool) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if not self._authorized():
            return
        ((version, manifest),) = body["versions"].items()
        ((tag, _),) = body["dist-tags"].items()
        (attachment,) = body["_attachments"].values()
        package = self.state.packages.get(name, {"name": name, "dist-tags": {}, "versions": {}})
        if version in package["versions"]:
            self._reply(403, {"error": "cannot publish over an existing version"})
            return
        self.state.uploads.append(
            Upload(staged, name, version, tag, body["access"], base64.b64decode(attachment["data"]))
        )
        if staged:
            self.state.staged.append(
                {
                    "id": STAGE_ID,
                    "packageName": name,
                    "version": version,
                    "tag": tag,
                    "shasum": manifest["dist"]["shasum"],
                }
            )
            self._reply(201, {"stageId": STAGE_ID})
            return
        package["versions"][version] = manifest
        package["dist-tags"][tag] = version
        self.state.packages[name] = package
        if self.state.fail_after_store:
            self._reply(500, {"error": "lost the answer"})
        else:
            self._reply(201, {"ok": True})


@contextmanager
def npm_registry() -> Iterator[RegistryState]:
    """Serve one empty registry on a free loopback port."""
    state = RegistryState()
    handler = type("Handler", (_Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    state.url = f"http://127.0.0.1:{server.server_port}/"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
