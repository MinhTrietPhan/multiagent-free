"""/docs: a question about every document of a folder (the model is a function here)."""
from datetime import date

import pytest
from hub import library, quick

CTX = quick.Context("telegram", 5, 5)
TODAY = date(2026, 12, 15)


@pytest.fixture
def place(tmp_path, monkeypatch):
    root = tmp_path / "Documents"
    folder = root / "Nhà" / "Hợp đồng"
    folder.mkdir(parents=True)
    filler = "Điều khoản chung về việc phối hợp giữa hai bên.\n" * 60
    (folder / "thue-nha.txt").write_text(f"HỢP ĐỒNG THUÊ NHÀ\n{filler}Hợp đồng có thời hạn đến ngày 30/12/2026.\n{filler}", encoding="utf-8")
    (folder / "internet.md").write_text(f"HỢP ĐỒNG INTERNET\n{filler}Hết hạn ngày 01/05/2028.\n{filler}", encoding="utf-8")
    (folder / "scan.pdf").write_bytes(b"not a pdf")
    (folder / ".env").write_text("KEY=1", encoding="utf-8")
    (folder / "credentials.json").write_text("{}", encoding="utf-8")
    (folder / "anh.jpg").write_bytes(b"x")
    where = {"Documents": [root]}
    monkeypatch.setattr(library, "roots", lambda: where)
    return folder


class Model:
    def __init__(self):
        self.prompts = []

    def __call__(self, agent, prompt):
        assert agent == "docs"
        self.prompts.append(prompt)
        return "thue-nha.txt hết hạn 30/12/2026"


def test_the_passages_that_matter_are_sent_and_gaps_are_named(place):
    model = Model()
    text = library.docs_command("hop dong | hợp đồng nào hết hạn trong năm nay?", CTX, ask=model, today=TODAY, room=5000)
    prompt, = model.prompts
    assert "30/12/2026" in prompt and "01/05/2028" in prompt and "Hôm nay là 15/12/2026" in prompt
    assert len(prompt) < 7500 and "KEY=1" not in prompt and "credentials" not in prompt
    assert "hết hạn 30/12/2026" in text and "Đã đọc 2 file" in text and "scan.pdf" in text.split("Chưa đọc được")[1]


def test_files_without_room_are_named(place):
    text = library.docs_command("hợp đồng | hết hạn khi nào?", CTX, ask=Model(), today=TODAY, room=1100)
    assert "Không đủ chỗ cho 1 file" in text


def test_text_is_kept_until_the_file_changes(place, monkeypatch):
    reads = []
    real = library.extract_text
    monkeypatch.setattr(library, "extract_text", lambda p: reads.append(p.name) or real(p))
    model = Model()
    for _ in range(2):
        library.docs_command("hợp đồng | giá thuê?", CTX, ask=model)
    assert sorted(reads) == ["internet.md", "scan.pdf", "thue-nha.txt"]
    (place / "internet.md").write_text("Giá mới 250k", encoding="utf-8")
    library.docs_command("| giá internet?", CTX, ask=model)                          # the same folder again
    assert reads[3:] == ["internet.md"] and "Giá mới 250k" in model.prompts[-1]


def test_folder_alone_costs_nothing(place):
    text = library.docs_command("Hợp đồng", CTX, ask=None)
    assert "3 file đọc được" in text and "thue-nha.txt" in text and ".env" not in text


def test_only_the_users_folders(place, tmp_path):
    (tmp_path / "Private").mkdir()
    assert "Không thấy thư mục" in library.docs_command(f"{tmp_path / 'Private'} | x là gì?", CTX, ask=None)
    assert "Không thấy thư mục" in library.docs_command(f"{place / '..' / '..' / '..' / 'Private'} | x?", CTX, ask=None)
    (place.parent / ".ssh").mkdir()
    assert library.folders_named(str(place.parent / ".ssh")) == []
    assert library.folders_named(str(place)) == [place.resolve()]


def test_two_folders_with_the_name_are_offered(place):
    other = place.parents[1] / "Công ty" / "hop-dong"
    other.mkdir(parents=True)
    (other / "a.txt").write_text("lương 10 triệu", encoding="utf-8")
    asked = library.docs_command("hợp đồng | lương bao nhiêu?", CTX, ask=None)
    number = next(i for i, line in enumerate(asked.splitlines()[1:], 1) if "Công ty" in line)
    model = Model()
    library.docs_command(f"chon {number}", CTX, ask=model)
    assert "lương bao nhiêu" in model.prompts[0] and "lương 10 triệu" in model.prompts[0]


def test_pages_are_kept_on_every_passage():
    found = library.chunks("[Trang 1]\n" + "a b " * 500 + "\n[Trang 2]\nngắn")
    assert len(found) > 2 and all(c.startswith("[Trang 1] ") for c in found[:-1]) and found[-1] == "[Trang 2] ngắn"
    assert max(map(len, found)) < library.CHUNK + 20


def test_sentences(place):
    (place.parents[1] / "du-an" / ".git").mkdir(parents=True)
    (place.parents[1] / "du-an" / "src").mkdir()
    assert quick.as_command("trong thư mục Hợp đồng, cái nào hết hạn trong năm nay?", CTX) == "/docs Hợp đồng | cái nào hết hạn trong năm nay?"
    assert library.as_command("đọc hết tài liệu trong thư mục hợp đồng: tổng tiền thuê là bao nhiêu")
    for other in ("trong thư mục src, file nào xử lý đăng nhập", "trong thư mục hợp đồng, sửa lỗi hàm login", "tìm file hợp đồng trong thư mục downloads",
                  "trong thư mục không có thật, có gì hay"):
        assert library.as_command(other) is None, other
