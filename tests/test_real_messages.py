"""Messages people really sent (private parts removed) and the agent the keyword router must pick; None = chat decides."""
import pytest
from hub.registry import AGENTS
from hub.supervisor import keyword_route

NAMES = [a.name for a in AGENTS]


@pytest.mark.parametrize("text, agent", [
    # orders to change code, also with a question word inside
    ("sửa lại tọa độ khởi tạo của rắn trong main.py thành bội số của BLOCK_SIZE (ví dụ: 340, 240) để đảm bảo logic va chạm "
     "hoạt động chính xác.", "code"),
    ("sửa lỗi logic va chạm khiến rắn không ăn được táo và cải thiện hiệu ứng hình ảnh cho mượt mà hơn", "code"),
    ("cải thiện game thành 3D thêm nhiều chứa ngại vật, tăng mức độ hoàn thiện của game", "code"),
    ("kiểm tra xem game bị lỗi gì", "code"),
    ("game con rắn hiện đang bị lỗi hãy tìm lỗi", "code"),
    ("code cho tôi dự án trò chơi con rắn đơn giản tạo thư mục ở desktop đi", "code"),
    ("viết 1 trang html chủ đề bạn tự chọn làm cho trang đó đẹp nhất có thể", "code"),
    ("đã sửa hàm đó rồi mà vẫn lỗi, sửa lại đi", "code"),
    # questions, not orders
    ("sửa lỗi trong main.py như thế nào", "qa"),
    ("sửa hàm parse_route trong cli.py thì có tác dụng gì?", "qa"),
    ("hàm parse_route trong cli.py làm gì? trả lời 2 câu", "qa"),
    ("giải thích dự án hiện tại cho tôi", "qa"),
    ("dự án này cần thêm chức năng gì cho theo kịp xu hướng bây giờ", "qa"),
    ("bạn có khả năng code ra 1 dự án từ con số 0 không", "chat"),
    ("bạn có thể code ra được 1 dự án không", "chat"),
    ("viết giúp tôi hàm đảo ngược chuỗi", "chat"),
    ("bạn có thể dùng lệnh để tắt máy không", "chat"),
    # told, not asked
    ("không thực sự đã code xong agent code rồi nhưng mà tôi chưa tạo project_context mới nên bạn không xem được á, "
     "bạn hãy xem trong mục agents/code đi", None),
    ("tin hot về AI hôm nay", "research"),
    ("Giá vàng rẻ nhất trong năm nay là bao nhiêu", "research"),
    ("ai đang hot trên tiktok", "research"),
])
def test_real_messages_reach_the_right_agent(text, agent):
    assert keyword_route(text, NAMES) == agent
