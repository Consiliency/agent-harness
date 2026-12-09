"""The T3 server's external Streamable HTTP client surface."""

from __future__ import annotations

import http.client
import json
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit


class T3Refused(ValueError):
    pass


def read_bearer(path: Path) -> str:
    # Opening nonblocking also avoids hanging on a malicious FIFO.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise T3Refused("T3 bearer must be a caller-owned 0600 file")
        token = stream.read(4097).strip()
    if not re.fullmatch(rb"[!-~]{1,4096}", token):
        raise T3Refused("invalid T3 bearer file")
    return token.decode("ascii")


class T3Client:
    def __init__(self, origin: str, bearer: str):
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise T3Refused("T3 host must be an HTTPS origin")
        self.hostname = parsed.hostname
        self.port = parsed.port
        self.bearer = bearer
        self.session = None
        self.request_id = 0

    def _post(self, method: str, params: dict, timeout: float, *, notification: bool = False):
        self.request_id += 1
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            message["id"] = self.request_id
        headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.bearer}",
            "Content-Type": "application/json",
            "t3-mode-limit": "auto-accept-edits/default",
        }
        if self.session is not None:
            headers.update({"Mcp-Session-Id": self.session, "MCP-Protocol-Version": "2025-06-18"})
        connection = http.client.HTTPSConnection(self.hostname, self.port, timeout=timeout)
        try:
            connection.request("POST", "/mcp", json.dumps(message), headers)
            response = connection.getresponse()
            if response.status == 401:
                raise T3Refused("T3 authorization expired or was revoked. Reapprove it in T3.")
            if response.status != 200:
                return response.status, None, None
            body = response.read(1024 * 1024 + 1)
            session = response.getheader("Mcp-Session-Id")
            event_stream = "text/event-stream" in response.getheader("Content-Type", "")
        finally:
            connection.close()
        if len(body) > 1024 * 1024:
            raise T3Refused("T3 reply exceeds the size limit")
        if event_stream:
            events = body.replace(b"\r\n", b"\n").split(b"\n\n")
            messages = (
                b"\n".join(line[5:].lstrip(b" ") for line in event.splitlines() if line.startswith(b"data:"))
                for event in events
            )
        else:
            messages = (body,)
        for raw in messages:
            if raw:
                reply = json.loads(raw)
                if isinstance(reply, dict) and reply.get("id") == self.request_id:
                    if reply.get("jsonrpc") == "2.0" and "error" not in reply:
                        return 200, session, reply.get("result")
                    break
        raise T3Refused("T3 returned an invalid RPC response")

    def _open(self, timeout: float) -> None:
        self.session = None
        status, session, result = self._post("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "phase-loop", "version": "1"},
        }, timeout)
        if (status != 200 or not session or not isinstance(result, dict)
                or result.get("protocolVersion") != "2025-06-18"):
            raise T3Refused("T3 MCP session was refused")
        self.session = session
        status, _, _ = self._post("notifications/initialized", {}, timeout, notification=True)
        if status != 202:
            raise T3Refused("T3 did not acknowledge initialization")

    def call(self, name: str, params: dict, timeout: float) -> dict:
        if self.session is None:
            self._open(min(timeout, 5))
        request = {"name": name, "arguments": params}
        status, _, result = self._post("tools/call", request, timeout)
        if status == 404:
            self._open(min(timeout, 5))
            status, _, result = self._post("tools/call", request, timeout)
        if status != 200 or not isinstance(result, dict) or result.get("isError") is True:
            raise T3Refused(f"T3 refused {name} (HTTP {status})")
        obj = result.get("structuredContent")
        if obj is None:
            obj = json.loads("".join(item.get("text", "") for item in result.get("content", [])))
        if not isinstance(obj, dict):
            raise T3Refused(f"T3 returned an invalid {name} result")
        return obj
