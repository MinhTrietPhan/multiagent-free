"""Agent registration."""
from ..base import AgentSpec
from .graph import build_pc_graph

SPEC = AgentSpec(
    name="pc",
    description=("PC Agent: dùng một ứng dụng trên máy tính thay người dùng (PMT Studio, Word, Excel…): bấm nút, nhập chữ, chọn, "
                 "đọc những gì đang hiện. Hỏi trước khi xoá, gửi, đăng."),
    node=build_pc_graph(),
    parallel_safe=False,  # waits for the user's approval
)
