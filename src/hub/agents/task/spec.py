"""Agent registration."""
from ..base import AgentSpec
from .graph import build_task_graph

SPEC = AgentSpec(
    name="task",
    description=("Task Agent: làm một việc trên máy tính mà chưa có lệnh sẵn, bằng một script bạn xem và duyệt trước khi chạy: sắp xếp thư mục, "
                 "đổi tên hàng loạt, tìm file trùng, xử lý Word/Excel/PDF/ảnh/video, lấy thông tin máy. Không dùng để sửa code của dự án."),
    node=build_task_graph(),
    parallel_safe=False,  # waits for the user's approval
)
