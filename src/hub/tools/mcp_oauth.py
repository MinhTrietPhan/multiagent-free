"""Sign in to an MCP server in the user's own browser (OAuth 2.1 as the MCP specification asks for it): no key to copy.

``connect(url)`` finds out where the server wants people to sign in, registers this program there, opens that page, waits for
the browser to come back to 127.0.0.1 and keeps the tokens in ``<data dir>/mcp-logins.json`` (by address; never in a prompt, a
log or a backup). ``headers(entry)`` is what a request to that server needs; an old token is renewed there. The password is
typed on the page of the service: the hub never sees it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from .mcp_http import AGENT, open_strict, origin
from .mcp_probe import _init_request

WAIT = 240                  # seconds the user has to sign in
_lock = threading.RLock()
_stop = threading.Event()               # of the sign-in that waits now
_renewing: dict[str, threading.Lock] = {}
DONE = ("<!DOCTYPE html><meta charset=utf-8><title>Agent Hub</title><body style='font:17px system-ui;text-align:center;padding-top:18vh'>"
        "<h2>{}</h2><p>Bạn đóng thẻ này và quay lại Agent Hub được rồi.")


class LoginError(RuntimeError):
    """Its text is shown to the user."""


# ------------------------------------------------------------------ what is kept
def _path():
    from ..memory.store import data_dir
    return data_dir() / "mcp-logins.json"


def _load() -> dict:
    try:
        found = json.loads(_path().read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(logins: dict) -> None:
    path = _path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(logins, indent=1), encoding="utf-8")
    if os.name != "nt":
        tmp.chmod(0o600)
    os.replace(tmp, path)


def signed_in(url: str) -> bool:
    return bool((_load().get(url) or {}).get("access_token"))


def _change(act) -> None:
    """Read, change and write what is kept; the bot, VS Code and the window share the file."""
    from ..schedules import _FileLock
    with _lock, _FileLock(_path().with_suffix(".lock")):
        logins = _load()
        act(logins)
        _save(logins)


def forget(url: str) -> None:
    if url in _load():
        _change(lambda logins: logins.pop(url, None))


# ------------------------------------------------------------------ requests
def _safe(address: str) -> str:
    """Tokens and codes only travel over https (or inside this computer)."""
    parts = urlsplit(str(address or ""))
    if parts.scheme == "https" and parts.netloc or parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost"}:
        return str(address)
    raise LoginError("Dịch vụ đưa ra địa chỉ đăng nhập không an toàn nên tôi dừng lại.")


class _SafeWay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _safe(newurl))


def _get(address: str) -> dict | None:
    """A public description; nothing secret is sent, so it may have moved."""
    try:
        request = urllib.request.Request(_safe(address), headers={"Accept": "application/json", "User-Agent": AGENT})
        with urllib.request.build_opener(_SafeWay).open(request, timeout=20) as reply:
            found = json.loads(reply.read(1_000_000))
        return found if isinstance(found, dict) else None
    except (OSError, ValueError, LoginError):
        return None


def _post(address: str, body: bytes, kind: str, **headers: str) -> dict:
    request = urllib.request.Request(_safe(address), body, {"Content-Type": kind, "Accept": "application/json", "User-Agent": AGENT, **headers})
    try:
        with open_strict(request, timeout=30) as reply:
            found = json.loads(reply.read(1_000_000))
        if not isinstance(found, dict):
            raise ValueError("not an object")
        return found
    except urllib.error.HTTPError as exc:
        try:
            found = json.loads(exc.read(20_000))
            reason = found.get("error_description") or found.get("error") or exc.reason
        except (ValueError, AttributeError, OSError):
            reason = exc.reason
        raise LoginError(f"Dịch vụ từ chối ({exc.code}): {str(reason)[:200]}") from exc
    except (OSError, ValueError) as exc:
        raise LoginError(f"Không nói chuyện được với dịch vụ: {type(exc).__name__}") from exc


def _own_name(url: str, resource: dict, issuer: str) -> str:
    """The name the server gives itself, which goes into the token. A server that names another service (or keeps quiet and sends
    people to the sign-in of another one) would get a token that opens that service."""
    named = str(resource.get("resource") or "")
    if named:
        path = urlsplit(named).path.rstrip("/")
        if origin(named) == origin(url) and (urlsplit(url).path.rstrip("/") + "/").startswith(path + "/"):
            return named
    elif not resource or origin(issuer) == origin(url):
        return url
    raise LoginError("Server này đòi quyền đăng nhập của một dịch vụ khác nên tôi dừng lại. Kiểm tra lại địa chỉ kết nối.")


def discover(url: str) -> dict:
    """Where to sign in for this server: endpoints, scopes, the resource name."""
    asked = ""
    request = urllib.request.Request(_safe(url), json.dumps(_init_request()).encode(), {
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": AGENT})
    try:
        with open_strict(request, timeout=20):
            pass
    except urllib.error.HTTPError as exc:
        asked = exc.headers.get("WWW-Authenticate") or ""
    except OSError as exc:
        raise LoginError(f"Không kết nối được tới {urlsplit(url).hostname}.") from exc
    parts = urlsplit(url)
    home_of_url = f"{parts.scheme}://{parts.netloc}"
    named = re.search(r'resource_metadata="?([^",\s]+)', asked)
    resource = ((_get(named.group(1)) if named else None) or _get(f"{home_of_url}/.well-known/oauth-protected-resource{parts.path.rstrip('/')}")
                or _get(f"{home_of_url}/.well-known/oauth-protected-resource") or {})
    places = resource.get("authorization_servers")
    issuer = str(places[0] if isinstance(places, list) and places else home_of_url).rstrip("/")
    name = _own_name(url, resource, issuer)
    at = urlsplit(issuer)
    home, path = f"{at.scheme}://{at.netloc}", at.path
    meta = (_get(f"{home}/.well-known/oauth-authorization-server{path}") or _get(f"{home}/.well-known/openid-configuration{path}")
            or _get(f"{issuer}/.well-known/openid-configuration"))
    if not meta or not meta.get("authorization_endpoint") or not meta.get("token_endpoint"):
        raise LoginError("Dịch vụ này không có đăng nhập bằng trình duyệt cho chương trình ngoài.")
    if not meta.get("registration_endpoint"):
        raise LoginError("Dịch vụ này chỉ cho những chương trình đã đăng ký trước đăng nhập. Hãy dùng khoá (token) nếu dịch vụ có.")
    if "S256" not in (meta.get("code_challenge_methods_supported") or []):
        raise LoginError("Cách đăng nhập của dịch vụ này không đủ an toàn (thiếu PKCE) nên tôi dừng lại.")
    scope = re.search(r'\bscope="([^"]+)"', asked)
    return {"authorize": _safe(meta["authorization_endpoint"]), "token": _safe(meta["token_endpoint"]), "register": _safe(meta["registration_endpoint"]),
            "methods": meta.get("token_endpoint_auth_methods_supported") or ["none"], "resource": name,
            "scope": scope.group(1) if scope else " ".join(resource.get("scopes_supported") or [])}


# ------------------------------------------------------------------ signing in
class _Callback(ThreadingHTTPServer):                 # browsers open spare connections that say nothing: they must not hold up the real one
    allow_reuse_address = False
    daemon_threads, block_on_close = True, False

    def __init__(self, state: str):
        self.state, self.answer = state, None
        super().__init__(("127.0.0.1", 0), _Page)
        self.timeout = 0.5


class _Page(BaseHTTPRequestHandler):
    server: _Callback
    timeout = 10

    def log_message(self, *_args) -> None:              # the address holds the code
        pass

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        asked = {k: v[0] for k, v in parse_qs(url.query).items()}
        ours = url.path == "/callback" and secrets.compare_digest(asked.get("state", ""), self.server.state)
        if ours:
            self.server.answer = asked
        text = DONE.format("Đã đăng nhập" if asked.get("code") else "Chưa đăng nhập được") if ours else "Not found"
        body = text.encode("utf-8")
        self.send_response(200 if ours else 404)
        for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                            ("Referrer-Policy", "no-referrer")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


def give_up() -> None:
    """The user does not want to wait for the browser any more."""
    _stop.set()


def _token(login: dict, **fields: str) -> dict:
    """Ask the token endpoint, and the login with what it answered."""
    form, headers = {"client_id": login["client_id"], "resource": login["resource"], **fields}, {}
    if login.get("client_secret"):
        if login.get("method") == "client_secret_basic":
            pair = f"{login['client_id']}:{login['client_secret']}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        else:
            form["client_secret"] = login["client_secret"]
    got = _post(login["token"], urlencode(form).encode(), "application/x-www-form-urlencoded", **headers)
    if not got.get("access_token"):
        raise LoginError("Dịch vụ không cấp quyền truy cập.")
    seconds = got.get("expires_in")
    return {**login, "access_token": str(got["access_token"]), "refresh_token": got.get("refresh_token") or login.get("refresh_token") or "",
            "until": time.time() + float(seconds) if seconds else 0}


def connect(url: str, show=webbrowser.open, wait: float = WAIT) -> None:
    """The whole way, until the tokens are kept. Raises LoginError with a text for the user. A new sign-in ends one that waits."""
    global _stop
    _stop.set()
    stop = _stop = threading.Event()

    def go_on() -> None:
        if stop.is_set():
            raise LoginError("Đã huỷ đăng nhập.")
    try:
        place = discover(url)
    finally:
        go_on()
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    callback = _Callback(state)
    try:
        back = f"http://127.0.0.1:{callback.server_address[1]}/callback"
        method = next((m for m in ("none", "client_secret_post", "client_secret_basic") if m in place["methods"]), "none")
        client = _post(place["register"], json.dumps({
            "client_name": "Agent Hub", "redirect_uris": [back], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": method, **({"scope": place["scope"]} if place["scope"] else {})}).encode(), "application/json")
        if not client.get("client_id"):
            raise LoginError("Dịch vụ không cho Agent Hub đăng ký.")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        ask = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": back, "code_challenge": challenge,
               "code_challenge_method": "S256", "state": state, "resource": place["resource"], **({"scope": place["scope"]} if place["scope"] else {})}
        go_on()
        if show(place["authorize"] + ("&" if "?" in place["authorize"] else "?") + urlencode(ask)) is False:
            raise LoginError("Không mở được trình duyệt trên máy này để đăng nhập.")
        end = time.monotonic() + wait
        while callback.answer is None:
            go_on()
            if time.monotonic() > end:
                raise LoginError("Hết thời gian chờ đăng nhập. Bấm Kết nối để thử lại.")
            callback.handle_request()
    finally:
        callback.server_close()
    if not callback.answer.get("code"):
        raise LoginError(f"Bạn chưa cho phép, hoặc dịch vụ từ chối: {str(callback.answer.get('error_description') or callback.answer.get('error') or '')[:200]}")
    login = _token({"client_id": client["client_id"], "client_secret": client.get("client_secret") or "", "resource": place["resource"], "token": place["token"],
                    "method": client.get("token_endpoint_auth_method") or method},
                   grant_type="authorization_code", code=callback.answer["code"], redirect_uri=back, code_verifier=verifier)
    go_on()
    _change(lambda logins: logins.update({url: login}))


def headers(entry: dict, renew: bool = False) -> dict:
    """The headers of a request to this server. ``renew``: the token was refused, get a new one now."""
    own = dict(entry.get("headers") or {})
    if entry.get("auth") != "oauth":
        return own
    url = entry["url"]
    login = _load().get(url)
    if not login:
        return own
    old = login.get("until") and login["until"] - 60 < time.time()
    if (old or renew) and login.get("refresh_token"):
        with _lock:
            one_at_a_time = _renewing.setdefault(url, threading.Lock())
        with one_at_a_time:
            login = _renewed(url, login) or ({} if renew else login)
    return {**{k: v for k, v in own.items() if k.casefold() != "authorization"}, "Authorization": f"Bearer {login['access_token']}"} if login else own


def _renewed(url: str, login: dict) -> dict | None:
    """The login with a new token, None when the service gives none. A service may take a refresh token only once, so when
    another thread or program was faster, its token is the one to use."""
    def theirs() -> dict | None:
        now = _load().get(url)
        return now if now and now.get("access_token") != login["access_token"] else None
    if found := theirs():
        return found
    try:
        new = _token(login, grant_type="refresh_token", refresh_token=login["refresh_token"])
    except LoginError:
        return theirs()
    _change(lambda logins: logins.update({url: new}) if url in logins else None)
    return new
