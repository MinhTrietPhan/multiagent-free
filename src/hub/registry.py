"""THE place to register agents. To add one: create hub/agents/<name>/ exposing SPEC, import it, append."""
from .agents.base import AgentSpec
from .agents.context import SPEC as context_spec
from .agents.qa import SPEC as qa_spec
from .agents.search import SPEC as search_spec
from .agents.research import SPEC as research_spec
from .agents.code import SPEC as code_spec
from .agents.git import SPEC as git_spec
from .agents.chat import SPEC as chat_spec

AGENTS: list[AgentSpec] = [qa_spec, search_spec, context_spec, research_spec, code_spec, git_spec, chat_spec]
DEFAULT_AGENT = "chat"      # what the supervisor falls back to when nothing else clearly fits

