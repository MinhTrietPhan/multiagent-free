"""Agent registration: builds the subgraph and the AgentSpec."""
from ..base import AgentSpec
from .graph import build_git_graph

SPEC = AgentSpec(
    name="git",
    description=("Git Agent: thao tác git trên dự án: xem trạng thái/diff, tạo nhánh, commit (Gemini viết message), "
                 "push, mở pull request bằng GitHub CLI và gộp nhánh. Mọi lệnh ghi đều cho xem trước và chờ người dùng duyệt."),
    node=build_git_graph(),
    parallel_safe=False,  # waits for the user's approval
    default_request="status",   # a bare /git shows the repository state
)
