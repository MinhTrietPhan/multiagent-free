"""The services the user can connect with a click (Cài đặt > Kết nối): MCP servers with a fixed address. Looked at 12/2026: the
``login`` ones say that a program they do not know may register and sign in with the browser, the ``open`` ones answered without
anything. A service may still refuse at the sign-in page; its reason is shown."""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .tools import mcp_oauth
from .tools.mcp import editing, load_mcp_servers
from .tools.mcp_client import remember_tools
from .tools.mcp_probe import probe


@dataclass(frozen=True)
class Connector:
    id: str
    name: str
    about: str
    url: str
    auth: str                      # login | key | open
    example: str
    key_help: str = ""


CATALOG = [
    Connector("notion", "Notion", "Tìm, đọc và viết trang, bảng", "https://mcp.notion.com/mcp", "login", "tìm trang kế hoạch quý 1 trong Notion"),
    Connector("github", "GitHub", "Repo, issue, pull request", "https://api.githubcopilot.com/mcp/", "key", "xem issue mới nhất trên GitHub của tôi",
              "Tạo token ở github.com/settings/personal-access-tokens, chỉ chọn những repo và quyền cần dùng."),
    Connector("canva", "Canva", "Tìm và tạo thiết kế", "https://mcp.canva.com/mcp", "login", "tìm thiết kế poster trong Canva"),
    Connector("dropbox", "Dropbox", "Tìm và đọc file đã lưu", "https://mcp.dropbox.com/mcp", "login", "tìm file hợp đồng trong Dropbox"),
    Connector("todoist", "Todoist", "Việc cần làm", "https://ai.todoist.net/mcp", "login", "hôm nay tôi có việc gì trong Todoist"),
    Connector("airtable", "Airtable", "Đọc và sửa bảng dữ liệu", "https://mcp.airtable.com/mcp", "login", "liệt kê các bảng trong Airtable"),
    Connector("linear", "Linear", "Issue và dự án của nhóm", "https://mcp.linear.app/mcp", "login", "issue nào của tôi trên Linear đang mở"),
    Connector("clickup", "ClickUp", "Công việc và tài liệu", "https://mcp.clickup.com/mcp", "login", "việc nào trong ClickUp sắp tới hạn"),
    Connector("monday", "monday.com", "Bảng công việc", "https://mcp.monday.com/mcp", "login", "xem bảng công việc trên monday"),
    Connector("miro", "Miro", "Bảng vẽ chung", "https://mcp.miro.com/", "login", "tóm tắt bảng brainstorm trong Miro"),
    Connector("sentry", "Sentry", "Lỗi của ứng dụng đang chạy", "https://mcp.sentry.dev/mcp", "login", "lỗi mới nhất trên Sentry là gì"),
    Connector("supabase", "Supabase", "Dự án và cơ sở dữ liệu", "https://mcp.supabase.com/mcp", "login", "liệt kê các bảng trong Supabase"),
    Connector("context7", "Context7", "Tài liệu mới nhất của thư viện code", "https://mcp.context7.com/mcp", "open", "dùng context7 tra cách khai báo route trong FastAPI"),
    Connector("deepwiki", "DeepWiki", "Hỏi về một repo GitHub công khai", "https://mcp.deepwiki.com/mcp", "open", "dùng deepwiki xem repo langgraph làm gì"),
    Connector("microsoft-learn", "Microsoft Learn", "Tài liệu của Microsoft", "https://learn.microsoft.com/api/mcp", "open", "tra Microsoft Learn cách dùng WinGet"),
    Connector("hugging-face", "Hugging Face", "Tìm model, dataset, bài báo", "https://huggingface.co/mcp", "open", "tìm trên Hugging Face model nhận dạng tiếng Việt"),
]
_BY_ID = {c.id: c for c in CATALOG}


def catalog(servers: dict) -> list[dict]:
    """With the name of the server that is this service, when it is connected already."""
    by_url = {s.get("url"): name for name, s in servers.items() if s.get("url")}
    return [{**asdict(c), "server": by_url.get(c.url, "")} for c in CATALOG]


def _keep(entry: dict, place) -> dict:
    """Test the server and keep it when it answers. ``place(servers)``: the name it gets among the servers there are now."""
    result = probe(entry, 60)
    if result["ok"]:
        with editing() as servers:
            result["name"] = name = place(servers)
            servers[name] = {**entry, "allowed_tools": (servers.get(name) or {}).get("allowed_tools") or []}
        remember_tools(name, load_mcp_servers()[name], result["full_tools"])
    result.pop("full_tools", None)
    return result


def _name_for(service: Connector, servers: dict) -> str:
    """The server that is this service already, else a name nobody has: the user may have a "github" of their own."""
    if same := next((name for name, s in servers.items() if s.get("url") == service.url), ""):
        return same
    taken = {*servers, *load_mcp_servers()}
    return next(name for name in (service.id, *(f"{service.id}-{n}" for n in range(2, 1000))) if name not in taken)


def add(connector_id: str, key: str = "", login=mcp_oauth.connect) -> dict:
    """Connect a service of the list: sign in when it needs that, try it, keep it."""
    service = _BY_ID.get(connector_id)
    if service is None:
        raise ValueError("Không có dịch vụ này trong danh sách.")
    entry: dict = {"url": service.url, "enabled": True, "description": service.about}
    key = " ".join(key.split())
    if service.auth == "key":
        if not key:
            raise ValueError("Cần dán token vào ô trước khi kết nối.")
        entry["headers"] = {"Authorization": f"Bearer {key}"}
    if service.auth == "login":
        entry["auth"] = "oauth"
        login(service.url)
    result = _keep(entry, lambda servers: _name_for(service, servers))
    if not result["ok"] and service.auth == "login":
        mcp_oauth.forget(service.url)
    return result


def login(name: str, sign_in=mcp_oauth.connect) -> dict:
    """Sign in (again) to a server that is configured already, also one the user typed in."""
    entry = load_mcp_servers().get(name)
    if entry is None or not entry.get("url") or entry.get("source") == "env":
        raise ValueError("Chỉ đăng nhập được vào kết nối có địa chỉ web.")
    url = entry["url"]
    sign_in(url)

    def place(servers: dict) -> str:
        if (servers.get(name) or {}).get("url") != url:                  # deleted or changed while the user was signing in
            if all(s.get("url") != url for s in servers.values()):
                mcp_oauth.forget(url)
            raise ValueError(f"Kết nối «{name}» vừa bị xoá hoặc đổi địa chỉ nên tôi không lưu.")
        return name
    headers = {k: v for k, v in (entry.get("headers") or {}).items() if k.casefold() != "authorization"}
    return _keep({**entry, "headers": headers, "auth": "oauth", "enabled": True}, place)
