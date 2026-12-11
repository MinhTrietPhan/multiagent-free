from ..base import AgentSpec
from .node import research_node

SPEC = AgentSpec(
    name="research",
    description=(
        "Research Web Agent: tra web để trả lời câu hỏi (so sánh, giá, thông số, cách làm, tài liệu), "
        "tổng hợp tin tức hoặc kiểm chứng thông tin; tự tìm, đọc, ghi chú, đi theo link và tìm tiếp phần "
        "còn thiếu, rồi trả lời có trích dẫn nguồn."
    ),
    node=research_node,
    parallel_safe=False,
)

__all__ = ["SPEC", "research_node"]
