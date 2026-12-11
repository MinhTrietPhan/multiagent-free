"""Agent registration."""
from ..base import AgentSpec
from .agent import build_data_node

SPEC = AgentSpec(
    name="data",
    description=("Data Agent: phân tích file dữ liệu CSV/TSV/JSON/Excel: tổng quan các cột, tổng/trung bình/đếm theo "
                 "nhóm, lọc, xếp hạng, biểu đồ. Python tính toán; Gemini chỉ đọc tên cột để hiểu câu hỏi khó."),
    node=build_data_node(),
    parallel_safe=False,
    default_request="tổng quan",
)
