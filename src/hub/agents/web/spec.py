"""Agent registration."""
from ..base import AgentSpec
from .graph import build_web_graph

SPEC = AgentSpec(
    name="web",
    description=("Web Agent: làm việc nhiều bước trên trang web: tìm, bấm, điền form, đăng ký, đặt lịch. Luôn hỏi trước khi "
                 "gửi; không nhập mật khẩu, không thanh toán."),
    node=build_web_graph(),
    parallel_safe=False,  # waits for the user's approval
)
