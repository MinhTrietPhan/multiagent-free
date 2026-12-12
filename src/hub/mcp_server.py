"""Agent Hub as an MCP server: other AI tools (Claude Code, Claude Desktop, Cursor...) call its agents.

    hub-mcp                      # stdio transport (what MCP clients launch)

Exposed tools (none of them writes to your projects):
* research        web research report with sources (Research Agent)
* ask_project     question about a project's code (QA Agent)
* search_code     find symbols/text in a project (built-in search tool, no LLM)
* project_context project map / context returned as text (context builder, no LLM, no file written)
* ask_document    question about a local PDF/DOCX/text file or image
* review_changes  review the uncommitted git changes of a project

The Code Agent is NOT exposed: it writes files and needs a human approval step, which an MCP call cannot
show. Every Gemini request still goes through the same gateway (redaction, rate limits, egress log),
and project paths must be inside HUB_WORKSPACE_ROOTS like everywhere else.

Each call runs in a fresh, in-memory thread: calls never share chat state. An agent that would ask a
follow-up question (e.g. "which project?") returns that question as text instead of waiting.
"""
from __future__ import annotations

import contextlib
import sys
import threading
import uuid
from pathlib import Path

INSTRUCTIONS = (
    "Agent Hub: local multi-agent tools backed by Gemini. Use `research` for web research with sources, "
    "`ask_project`/`search_code`/`project_context` to understand a local codebase (absolute project_path "
    "inside the user's HUB_WORKSPACE_ROOTS), `ask_document` for a local PDF/DOCX/text/image file and "
    "`review_changes` for uncommitted git changes. Results are text in Vietnamese."
)
MAX_CONTEXT_CHARS = 80_000
NO_FOLLOW_UP = ("\n\n(Agent cần thêm thông tin; qua MCP không trả lời tiếp được. "
                "Gọi lại với yêu cầu rõ hơn, ví dụ project_path tuyệt đối.)")


class HubTools:
    """Plain-Python core of the server (testable without the `mcp` package)."""

    def __init__(self, app=None):
        self._app = app
        self._lock = threading.Lock()      # one graph run at a time: agents share caches and the gateway

    @property
    def app(self):
        if self._app is None:
            from langgraph.checkpoint.memory import MemorySaver

            from .graph import build_hub
            self._app = build_hub(checkpointer=MemorySaver())
        return self._app

    @contextlib.contextmanager
    def _call(self):
        """Serialize calls and keep stdout clean: on stdio it is the MCP protocol channel."""
        from .model_router import TRACKER
        with self._lock, contextlib.redirect_stdout(sys.stderr):
            TRACKER.begin_turn()
            yield TRACKER

    @staticmethod
    def _with_cost(text: str, tracker) -> str:
        summary = tracker.turn_summary()
        return f"{text}\n\n{summary}" if summary else text

    def run_agent(self, agent: str, text: str) -> str:
        from langchain_core.messages import HumanMessage

        from .checkpoint import delete_thread
        config = {"configurable": {"thread_id": f"mcp-{uuid.uuid4().hex[:12]}"}}
        with self._call() as tracker:
            try:
                result = self.app.invoke({"messages": [HumanMessage(text)], "forced": agent}, config)
                if "__interrupt__" in result:
                    reply = str(result["__interrupt__"][0].value) + NO_FOLLOW_UP
                else:
                    reply = str(result["messages"][-1].content)
            except Exception as exc:
                reply = f"Agent {agent} gặp lỗi: {type(exc).__name__}: {exc}"
            finally:
                delete_thread(getattr(self.app, "checkpointer", None), config["configurable"]["thread_id"])
            from .usage import record_turn
            record_turn(text, agent, "mcp")
            return self._with_cost(reply, tracker)

    @staticmethod
    def _project(project_path: str) -> str:
        from .agents.code.security import in_workspace
        path = Path(project_path or "").expanduser()
        if not project_path or not path.is_absolute() or not path.is_dir():
            raise ValueError(f"project_path phải là thư mục tuyệt đối có thật: {project_path!r}")
        if not in_workspace(path):
            raise ValueError(f"{path} nằm ngoài HUB_WORKSPACE_ROOTS và các thư mục đã cho phép. Cho phép bằng `/allow {path}` trong Agent Hub (CLI, Telegram hoặc VS Code).")
        return str(path.resolve())

    # ---- tools ----------------------------------------------------------------------------------
    def research(self, query: str, deep: bool = False) -> str:
        return self.run_agent("research", f"deep {query}" if deep else query)

    def ask_project(self, question: str, project_path: str) -> str:
        return self.run_agent("qa", f'trong dự án "{self._project(project_path)}" {question}')

    def search_code(self, query: str, project_path: str, max_results: int = 30) -> str:
        """Direct tool call (no LLM): the search agent would also search the words of the path."""
        from .tools.builtin import search_project
        root = self._project(project_path)
        with self._call():
            return search_project(root, query, max(1, min(int(max_results), 200)))

    def project_context(self, project_path: str, mode: str = "map") -> str:
        """Returned as text (no PROJECT_CONTEXT file is written into the project), capped in size."""
        from .agents.context.graph import build_context
        mode = mode if mode in {"map", "balanced", "full"} else "map"
        root = self._project(project_path)
        with self._call():
            text = build_context(root, mode)
        if len(text) > MAX_CONTEXT_CHARS:
            text = (text[:MAX_CONTEXT_CHARS] + f"\n\n[… cắt bớt {len(text) - MAX_CONTEXT_CHARS:,} ký tự; "
                    "dùng mode=map hoặc ask_project/search_code cho phần cụ thể]")
        return text

    def ask_document(self, path: str, question: str = "") -> str:
        from .documents import ask_file
        with self._call() as tracker:
            return self._with_cost(ask_file(path, question), tracker)

    def review_changes(self, project_path: str) -> str:
        from .review import run_review
        root = self._project(project_path)
        with self._call() as tracker:
            return self._with_cost(run_review(root, root), tracker)


def build_server(tools: HubTools | None = None):
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise SystemExit('Cần package MCP: pip install -e ".[mcp]"') from exc
    tools = tools or HubTools()
    server = FastMCP("agent-hub", instructions=INSTRUCTIONS)

    @server.tool()
    def research(query: str, deep: bool = False) -> str:
        """Web research: plans searches, reads sources, cross-checks and returns a report with links.
        deep=True does a deeper pass (up to 3 LLM requests)."""
        return tools.research(query, deep)

    @server.tool()
    def ask_project(question: str, project_path: str) -> str:
        """Answer a question about the code of a local project (architecture, where/how something works).
        project_path: absolute path of the project folder."""
        return tools.ask_project(question, project_path)

    @server.tool()
    def search_code(query: str, project_path: str, max_results: int = 30) -> str:
        """Find functions, classes or text in a local project; returns path:Lline: text (no LLM call).
        Secret and .hubignore files are never searched. project_path: absolute path."""
        return tools.search_code(query, project_path, max_results)

    @server.tool()
    def project_context(project_path: str, mode: str = "map") -> str:
        """Context document of a local project, returned as text (no LLM call, nothing written):
        map = tree + skeletons, balanced = + main files in full, full = all code (capped)."""
        return tools.project_context(project_path, mode)

    @server.tool()
    def ask_document(path: str, question: str = "") -> str:
        """Ask about a local PDF, DOCX, text/code file or image (png/jpg/webp). Empty question = summary."""
        return tools.ask_document(path, question)

    @server.tool()
    def review_changes(project_path: str) -> str:
        """Review the uncommitted git changes of a local project (bugs, risks, missing tests)."""
        return tools.review_changes(project_path)

    return server


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv()
    build_server().run()       # stdio


if __name__ == "__main__":
    main()
