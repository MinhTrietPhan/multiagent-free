"""THE place to register agents. To add one: create hub/agents/<name>/ exposing SPEC, import it, append."""
from .agents.base import AgentSpec
from .agents.context import SPEC as context_spec
from .agents.qa import SPEC as qa_spec
from .agents.search import SPEC as search_spec
from .agents.research import SPEC as research_spec
from .agents.code import SPEC as code_spec
from .agents.git import SPEC as git_spec
from .agents.run import SPEC as run_spec
from .agents.data import SPEC as data_spec
from .agents.browse import SPEC as browse_spec
from .agents.web import SPEC as web_spec
from .agents.pc import SPEC as pc_spec
from .agents.task import SPEC as task_spec
from .agents.manager import SPEC as manager_spec
from .agents.chat import SPEC as chat_spec

AGENTS: list[AgentSpec] = [qa_spec, search_spec, context_spec, research_spec, code_spec, git_spec, run_spec, data_spec, browse_spec, web_spec, pc_spec, task_spec, manager_spec, chat_spec]
DEFAULT_AGENT = "chat"      # what the supervisor falls back to when nothing else clearly fits


def default_request(name: str | None) -> str:
    """Text a bare `/<name>` stands for ('' when that agent needs a request)."""
    return next((a.default_request for a in AGENTS if a.name == name), "")

