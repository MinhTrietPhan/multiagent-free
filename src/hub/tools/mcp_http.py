"""One MCP message over HTTP, for the client, the connection test and the sign-in.

A key never goes to an address the user did not enter: a server that sends us elsewhere is refused (another path on the same
server is fine). The answer may be plain JSON or a stream of events that stays open; reading stops at the answer.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

AGENT = "agent-hub/0.3"          # some services refuse the name urllib gives itself
MAX_ANSWER = 20 * 2**20


class Refused(RuntimeError):
    """An HTTP status that is not a success. ``body``: the beginning of what the server said."""

    def __init__(self, code: int, text: str, headers=None, body: str = ""):
        super().__init__(text)
        self.code, self.headers, self.body = code, headers or {}, body


class BadAnswer(ValueError):
    """What came back is not MCP."""


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None                                  # urllib would send the same headers, keys included, to the new address


open_strict = urllib.request.build_opener(_Stay).open


def origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(str(url or ""))
    return parts.scheme.casefold(), (parts.hostname or "").casefold(), parts.port or {"https": 443, "http": 80}.get(parts.scheme.casefold())


def _open(request: urllib.request.Request, timeout: float, again: bool = True):
    try:
        return open_strict(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        place = urljoin(request.full_url, exc.headers.get("Location") or "") if 300 <= exc.code < 400 else ""
        if place and origin(place) != origin(request.full_url):
            raise Refused(exc.code, f"server muốn chuyển sang địa chỉ khác ({urlsplit(place).hostname}) nên tôi dừng lại, không gửi khoá tới đó. "
                                    "Nếu bạn tin địa chỉ mới thì sửa kết nối này") from exc
        if place and exc.code in {307, 308} and again:                    # "/mcp" -> "/mcp/" on the same server
            return _open(urllib.request.Request(place, request.data, dict(request.header_items()), method="POST"), timeout, again=False)
        try:
            body = exc.read(4000).decode("utf-8", errors="replace")
        except OSError:
            body = ""
        raise Refused(exc.code, f"HTTP {exc.code}: {exc.reason}", exc.headers, body) from exc


def _find(data, rid) -> dict | None:
    """The answer to message ``rid`` in one JSON value (servers may answer with a list)."""
    return next((d for d in (data if isinstance(data, list) else [data]) if isinstance(d, dict) and d.get("id") == rid and ("result" in d or "error" in d)), None)


def _json(text: str):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise BadAnswer("server trả lời không đúng chuẩn MCP, xem lại địa chỉ") from exc


def _from_stream(response, rid, end: float) -> dict:
    data, size = [], 0
    for raw in response:                             # lines end at \n only: U+2028 inside a text is not an end
        size += len(raw)
        if time.monotonic() > end:
            raise TimeoutError("server trả lời quá lâu")
        if size > MAX_ANSWER:
            raise BadAnswer("server trả lời quá dài")
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            if (found := _find(_json("\n".join(data)), rid)) is not None:
                return found
            data = []
    if data and (found := _find(_json("\n".join(data)), rid)) is not None:
        return found
    raise BadAnswer("không thấy câu trả lời trong luồng SSE")


def post(url: str, message: dict, headers: dict, timeout: float) -> tuple[dict, str]:
    """(answer, session id). Raises Refused, BadAnswer or OSError. A notification has the answer {}."""
    end = time.monotonic() + timeout
    request = urllib.request.Request(url, json.dumps(message).encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": AGENT, **headers})
    with _open(request, timeout) as response:
        session = response.headers.get("Mcp-Session-Id") or ""
        if "id" not in message:
            return {}, session
        if "text/event-stream" in (response.headers.get("Content-Type") or ""):
            return _from_stream(response, message["id"], end), session
        body = response.read(MAX_ANSWER + 1)
    if len(body) > MAX_ANSWER:
        raise BadAnswer("server trả lời quá dài")
    data = _json(body.decode("utf-8", errors="replace"))
    if (found := _find(data, message["id"])) is None and isinstance(data, dict) and ("result" in data or "error" in data):
        found = data                                 # an error before the id was read has none
    if found is None:
        raise BadAnswer("server trả lời không đúng chuẩn MCP, xem lại địa chỉ")
    return found, session


def result(reply: dict) -> dict:
    """The result of an answer, {} when it is not an object."""
    return reply["result"] if isinstance(reply.get("result"), dict) else {}


def error_text(reply: dict) -> str:
    error = reply.get("error")
    return str((error.get("message") if isinstance(error, dict) else "") or error)


def tidy_tools(raw) -> list[dict]:
    """The tools a server lists, in the shape everything else counts on."""
    out = []
    for tool in raw if isinstance(raw, list) else []:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"]:
            continue
        schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
        if not isinstance(schema.get("properties", {}), dict) or not isinstance(schema.get("required", []), list):
            schema = {}
        out.append({"name": tool["name"], "description": " ".join(str(tool.get("description") or "").split())[:300], "schema": schema})
    return out
