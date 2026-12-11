"""Agent registration."""
from ..base import AgentSpec
from .agent import build_browse_node

SPEC = AgentSpec(
    name="browse",
    description=("Browser Agent: mở một trang web hoặc web app đang chạy ở localhost bằng trình duyệt ẩn, chụp màn "
                 "hình, báo lỗi console/request hỏng và nội dung trang; hỏi thêm về trang thì 1 request. Không đăng "
                 "nhập, không điền form."),
    node=build_browse_node(),
    parallel_safe=False,
)
