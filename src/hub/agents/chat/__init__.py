from ..base import AgentSpec
from .graph import build_chat_graph
from .node import chat_node

SPEC = AgentSpec(
    name="chat",
    description=("General Chat Agent: trò chuyện, chào hỏi, cảm ơn; hỏi Agent Hub làm được gì và dùng thế nào; "
                 "câu hỏi kiến thức lập trình/kỹ thuật chung KHÔNG gắn với code của một dự án cụ thể "
                 "(vd 'decorator là gì', 'so sánh FastAPI và Flask'); viết code mẫu ngay trong câu trả lời "
                 "mà không sửa file; câu hỏi nối tiếp cuộc trò chuyện; việc cần các tool MCP người dùng đã kết nối "
                 "(vd tra GitHub issue/PR, truy vấn database, đọc tài liệu qua MCP). Dùng khi không cần đọc dự án, "
                 "không cần tra web và không cần sửa file."),
    node=build_chat_graph(),
    parallel_safe=True,
    parallel_node=chat_node,    # in parallel runs: no MCP tools (no question can be asked there)
)
__all__ = ["SPEC"]
