"""Agent registration."""
from ..base import AgentSpec
from .graph import build_manager_graph

SPEC = AgentSpec(
    name="manager",
    description=("Agent quản lý: nhận một việc nhiều bước khác loại, tự chọn agent và công cụ, làm từng bước rồi xem kết quả mới quyết định bước sau; "
                 "nhờ nhiều agent phụ cùng tra một câu, so kết quả trái nhau rồi phân xử."),
    node=build_manager_graph(),
    parallel_safe=False,  # its agents wait for the user's approval
)
