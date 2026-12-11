"""Agent registration: builds the subgraph and the AgentSpec."""
from ..base import AgentSpec
from .graph import build_run_graph

SPEC = AgentSpec(
    name="run",
    description=("Run Agent: chạy lệnh trong thư mục dự án (test, build, cài thư viện, chạy chương trình) và cho xem "
                 "kết quả, không gọi Gemini. Lệnh cài đặt hoặc lệnh lạ chờ người dùng duyệt; shell/xoá file bị chặn."),
    node=build_run_graph(),
    parallel_safe=False,  # may wait for the user's approval
    default_request="test",   # a bare /run runs the project's tests
)
