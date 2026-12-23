"""Connections: signing in with the browser (against a server of this test), the list of services, renewing a token."""
import base64
import hashlib
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from hub import connectors
from hub.tools import mcp_oauth
from hub.tools.mcp import load_mcp_servers, save_mcp_servers
from hub.tools.mcp_client import McpError, call_tool, close_all


class Service:
    """An MCP server with its sign-in page, as the real ones answer."""

    def __init__(self):
        service = self
        self.good, self.asked, self.forms, self.refresh = "t1", {}, [], True
        self.meta = {"code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"]}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, data, code=200, **headers):
                body = json.dumps(data).encode()
                self.send_response(code)
                for k, v in {"Content-Type": "application/json", "Content-Length": str(len(body)), **headers}.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/meta":
                    return self.reply({"resource": f"{service.url}/mcp", "authorization_servers": [service.url], "scopes_supported": ["read"]})
                if self.path == "/.well-known/oauth-authorization-server":
                    return self.reply({"authorization_endpoint": f"{service.url}/login", "token_endpoint": f"{service.url}/token",
                                       "registration_endpoint": f"{service.url}/register", **service.meta})
                return self.reply({}, 404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/register":
                    service.registered = json.loads(body)
                    return self.reply({"client_id": "c1"}, 201)
                if self.path == "/token":
                    form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
                    service.forms.append(form)
                    if form["grant_type"] == "refresh_token":
                        if not service.refresh:
                            return self.reply({"error": "invalid_grant"}, 400)
                        service.good = "t2"
                    return self.reply({"access_token": service.good, "refresh_token": "r1", "expires_in": 3600})
                if self.headers.get("Authorization") != f"Bearer {service.good}":
                    return self.reply({}, 401, WWW_Authenticate=f'Bearer resource_metadata="{service.url}/meta"')
                message = json.loads(body)
                results = {"initialize": {"serverInfo": {"name": "S"}}, "tools/list": {"tools": [{"name": "find"}]},
                           "tools/call": {"content": [{"type": "text", "text": "found"}]}}
                return self.reply({"jsonrpc": "2.0", "id": message.get("id"), "result": results.get(message["method"], {})})
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def browser(self, address, answer=None, state=None):
        """What the user's browser does: signs in and is sent back."""
        self.asked = {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}
        back = f"{self.asked['redirect_uri']}?{answer or 'code=abc'}&state={state or self.asked['state']}"

        def go():
            try:
                urllib.request.urlopen(back, timeout=5).read()
            except urllib.error.HTTPError:
                pass
        threading.Thread(target=go, daemon=True).start()


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    made = Service()
    monkeypatch.setattr(connectors, "_BY_ID", {"thu": connectors.Connector("thu", "Thử", "a", f"{made.url}/mcp", "login", "x")})
    yield made
    close_all()
    made.http.shutdown()
    made.http.server_close()


def sign_in(service, **more):
    return lambda url: mcp_oauth.connect(url, show=lambda a: service.browser(a, **more), wait=10)


def test_signing_in_keeps_the_token_out_of_the_configuration(service, tmp_path):
    result = connectors.add("thu", login=sign_in(service))
    assert result["ok"] and [t["name"] for t in result["tools"]] == ["find"]
    entry = load_mcp_servers()["thu"]
    assert entry["auth"] == "oauth" and "t1" not in (tmp_path / "mcp.json").read_text(encoding="utf-8")
    proof = base64.urlsafe_b64encode(hashlib.sha256(service.forms[0]["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert service.asked["code_challenge"] == proof and service.asked["resource"] == service.forms[0]["resource"] == f"{service.url}/mcp"
    assert service.asked["scope"] == "read" and service.registered["redirect_uris"] == [service.asked["redirect_uri"]]
    assert call_tool("thu", "find", {}) == "found"


def test_a_refused_token_is_renewed_once_and_then_the_user_is_asked(service):
    connectors.add("thu", login=sign_in(service))
    service.good = "changed"
    assert call_tool("thu", "find", {}) == "found" and service.forms[-1]["grant_type"] == "refresh_token"
    service.good, service.refresh = "changed", False
    with pytest.raises(McpError, match="đăng nhập lại"):
        call_tool("thu", "find", {})
    service.good, service.refresh = "t3", True
    assert connectors.login("thu", sign_in(service))["ok"]
    save_mcp_servers({"tay": {"url": f"{service.url}/mcp"}})                      # typed in first, signed in later
    with pytest.raises(McpError):
        call_tool("tay", "find", {})
    assert connectors.login("tay", sign_in(service))["ok"] and call_tool("tay", "find", {}) == "found"


def test_a_sign_in_that_fails_leaves_nothing(service):
    with pytest.raises(mcp_oauth.LoginError, match="access_denied"):
        connectors.add("thu", login=sign_in(service, answer="error=access_denied"))
    with pytest.raises(mcp_oauth.LoginError, match="Hết thời gian"):              # an answer that is not to our question
        connectors.add("thu", login=lambda url: mcp_oauth.connect(url, show=lambda a: service.browser(a, state="other"), wait=1))
    with pytest.raises(mcp_oauth.LoginError, match="huỷ"):
        connectors.add("thu", login=lambda url: mcp_oauth.connect(url, show=lambda a: mcp_oauth.give_up(), wait=10))
    service.meta = {}
    with pytest.raises(mcp_oauth.LoginError, match="PKCE"):
        connectors.add("thu", login=sign_in(service))
    service.meta = {"code_challenge_methods_supported": ["S256"], "token_endpoint": "http://example.com/token"}
    with pytest.raises(mcp_oauth.LoginError, match="không an toàn"):
        connectors.add("thu", login=sign_in(service))
    assert not load_mcp_servers() and not mcp_oauth.signed_in(f"{service.url}/mcp")


def test_a_key_is_needed_and_a_wrong_one_is_not_kept(service, monkeypatch):
    monkeypatch.setattr(connectors, "_BY_ID", {"k": connectors.Connector("k", "K", "a", f"{service.url}/mcp", "key", "x")})
    with pytest.raises(ValueError, match="token"):
        connectors.add("k")
    assert not connectors.add("k", "wrong")["ok"] and not load_mcp_servers()
    assert connectors.add("k", " t1 ")["ok"] and load_mcp_servers()["k"]["headers"] == {"Authorization": "Bearer t1"}


def test_the_list_knows_what_is_connected_and_a_token_only_goes_to_its_address(service):
    save_mcp_servers({"ghi-chu": {"url": connectors.CATALOG[0].url, "auth": "oauth"}})
    listed = {c["id"]: c["server"] for c in connectors.catalog(load_mcp_servers())}
    assert listed["notion"] == "ghi-chu" and listed["github"] == ""
    assert all(c.url.startswith("https://") and c.auth in {"login", "key", "open"} for c in connectors.CATALOG)
    mcp_oauth.connect(f"{service.url}/mcp", show=service.browser, wait=10)
    assert mcp_oauth.headers({"url": f"{service.url}/mcp", "auth": "oauth"}) == {"Authorization": "Bearer t1"}
    assert mcp_oauth.headers({"url": f"{service.url}/other", "auth": "oauth"}) == {}


def test_a_connected_service_is_recognised_by_its_name(service):
    from hub.supervisor import _mentions_mcp
    save_mcp_servers({"hugging-face": {"url": "https://example.com/mcp"}, "notion": {"url": "https://example.org/mcp", "enabled": False}})
    assert _mentions_mcp("tìm trên hugging face model tiếng việt") and _mentions_mcp("dùng hugging-face")
    assert not _mentions_mcp("tìm trong notion") and not _mentions_mcp("a hugging-faces b")
