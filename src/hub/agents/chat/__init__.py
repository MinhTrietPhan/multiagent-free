from ..base import AgentSpec
from .node import chat_node

SPEC = AgentSpec(
    name="chat",
    description=("General Chat Agent: trò chuyện, chào hỏi, cảm ơn; hỏi Agent Hub làm được gì và dùng thế nào; "
                 "câu hỏi kiến thức lập trình/kỹ thuật chung KHÔNG gắn với code của một dự án cụ thể "
                 "(vd 'decorator là gì', 'so sánh FastAPI và Flask'); viết code mẫu ngay trong câu trả lời "
                 "mà không sửa file; câu hỏi nối tiếp cuộc trò chuyện. Dùng khi không cần đọc dự án, "
                 "không cần tra web và không cần sửa file."),
    node=chat_node,
    parallel_safe=True,
)
__all__ = ["SPEC"]
