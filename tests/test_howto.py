"""How to use an app from its link: help centre, articles, then a tutorial video. No network, no model."""
import pytest
from langchain_core.messages import AIMessage

from hub import video
from hub.agents.research import howto
from hub.agents.research.collectors.fetch import FetchError
from hub.agents.research.link import summarize_link
from hub.opener import Video

HOME = "https://www.capcut.com"
ADVERT = "CapCut is the all-in-one editor for everyone. " * 10
STEPS = "**CapCut** để dựng video.\n1. Bấm \"New project\" [1].\n2. Bấm \"Export\" [1]."
WATCHED = "**CapCut** để dựng video.\n1. Bấm \"New project\" [0:26].\n2. Bấm \"Export\" [1:36]."
LESSONS = [Video("a" * 11, "Obsidian 4 - ghép CapCut vào ghi chú", "A", "10:00"), Video("b" * 11, "Cách dùng CapCut cho người mới", "B", "12:00"),
           Video("c" * 11, "Cách dùng CapCut từ A đến Z", "C", "3:00:00"), Video("d" * 11, "Học Canva", "D", "5:00")]


class Model:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def __call__(self, agent):
        self.asked.append([agent, ""])
        return self

    def invoke(self, data, **_kwargs):
        self.asked[-1][1] = data if isinstance(data, str) else data[0].content[1]["text"]
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return AIMessage(content=reply)

    @property
    def agents(self):
        return [agent for agent, _prompt in self.asked]


class Search:
    def __init__(self, *rows):
        self.rows, self.queries = list(rows), []

    def search(self, query, intent=None):
        self.queries.append(query)
        return [dict(r) for r in self.rows]


def pages(**known):
    """A small web: address without https:// and dots → (text, links)."""
    def fetch(url):
        for key, (text, links) in known.items():
            if url.removeprefix("https://").replace(".", "_").replace("/", "__").replace("-", "_") == key:
                return text, url, None, links
        raise FetchError("404", category="not_found")
    return fetch


def ask(question, model, *, search=None, fetch=None, videos=lambda _q: [], url=HOME, page="", links=None):
    return howto.guide(url, question, page, links, searcher=search or Search(), fetcher=fetch or pages(), llm_factory=model, videos=videos)


@pytest.mark.parametrize("url, name", [("https://www.canva.com/vi_vn/", "canva"), ("https://notebooklm.google.com", "google notebooklm"), ("https://web.zalo.me", "zalo"), ("https://app.diagrams.net", "diagrams"),
                                       ("https://www.thegioididong.com.vn/x", "thegioididong"), ("https://help.figma.com", "figma"), ("https://google.com", "google")])
def test_the_name_of_the_app(url, name):
    assert howto.app_name(url) == name


@pytest.mark.parametrize("text", ["cách dùng", "web này dùng làm gì, chỉ tôi cách dùng", "dùng sao", "làm sao để tạo bài hát", "cách thêm phụ đề tự động", "hướng dẫn mình với", "dùng thế nào", "chỉ em làm thumbnail", "how to use"])
def test_wants_to_be_shown(text):
    assert howto.wants_steps(text)


@pytest.mark.parametrize("text", ["", "tóm tắt", "trang này nói gì", "giá bao nhiêu", "dùng để làm gì", "bài này đây tôi chưa hiểu", "bản miễn phí khác gì bản pro", "dịch giúp tôi"])
def test_wants_something_else(text):
    assert not howto.wants_steps(text)


def test_only_questions_about_the_app_are_looked_up_elsewhere():
    assert howto.can_help(HOME, "bản pro giá bao nhiêu") and howto.can_help(HOME + "/a/b/c", "cách dùng")
    assert not howto.can_help(HOME, "") and not howto.can_help(HOME, "tóm tắt trang này") and not howto.can_help("https://bao.vn/tin/2026/bai", "giá vàng bao nhiêu")


def test_the_help_centre_answers_without_a_search_engine():
    """The free search engines refuse programs (25/12/2026): the app's own help pages are enough."""
    model = Model(STEPS)
    fetch = pages(www_capcut_com__help=("Help " * 20, [{"url": "https://www.capcut.com/help/getting-started", "text": "Getting started"}, {"url": "https://www.capcut.com/login", "text": "Log in to get started"},
                                                       {"url": "https://other.com/getting-started", "text": "Getting started"}]),
                  www_capcut_com__help__getting_started=("Open CapCut and press New project. " * 30, []))
    reply = ask("cách dùng", model, fetch=fetch)
    assert "1. Bấm \"New project\" [1]." in reply and "[1] [Getting started](https://www.capcut.com/help/getting-started)" in reply and "Cách dùng CapCut" in reply
    assert model.agents == ["research"] and "login" not in reply and "other.com" not in model.asked[0][1]


def test_a_general_question_does_not_take_one_trick_of_the_app():
    trick = {"url": "https://bao.vn/dragon-ball", "title": "Cách làm ảnh Dragon Ball bằng CapCut", "snippet": ""}
    model = Model(WATCHED)
    reply = ask("web này dùng làm gì, chỉ tôi cách dùng", model, search=Search(trick), fetch=pages(bao_vn__dragon_ball=("CapCut Dragon Ball. " * 60, [])), videos=lambda _q: LESSONS)
    assert model.agents == ["video"] and "Dragon" not in reply and "[0:26]" in reply and "🎬 [Cách dùng CapCut cho người mới](https://www.youtube.com/watch?v=" + "b" * 11 in reply
    asked = Model(STEPS)
    assert "Dragon Ball" in ask("cách làm ảnh dragon ball", asked, search=Search(trick), fetch=pages(bao_vn__dragon_ball=("CapCut Dragon Ball. " * 60, []))) and asked.agents == ["research"]


GUIDE = {"url": "https://bao.vn/capcut", "title": "Cách dùng CapCut", "snippet": "các bước"}
READ = pages(bao_vn__capcut=("Mở CapCut rồi bấm New project. " * 30, []))


def test_a_video_when_the_pages_are_not_enough_and_a_second_when_the_first_is_not():
    model = Model("**CapCut**\nTHIEU", "THIEU", WATCHED)
    reply = ask("cách dùng", model, search=Search(GUIDE), fetch=READ, videos=lambda _q: [LESSONS[1], Video("e" * 11, "CapCut tutorial for beginners", "E", "8:00"), Video("f" * 11, "Hướng dẫn CapCut", "F", "8:00")])
    assert model.agents == ["research", "video", "video"] and "b" * 11 in reply and "e" * 11 not in reply and "THIEU" not in reply and "[1:36]" in reply


def test_what_was_found_is_shown_with_a_warning_when_no_video_helps(monkeypatch):
    reply = ask("cách dùng", Model("THIEU\n**CapCut** để dựng video [1]."), search=Search(GUIDE), fetch=READ)
    assert "THIEU" not in reply and "⚠" in reply and "để dựng video" in reply
    monkeypatch.setenv("HUB_VIDEO", "false")
    assert not video.enabled() and "⚠" in ask("cách dùng", Model("THIEU\nMột phần [1]."), search=Search(GUIDE), fetch=READ, videos=lambda _q: LESSONS)


def test_no_quota_shows_the_links_and_nothing_found_is_empty():
    reply = ask("cách dùng", Model(RuntimeError("quota")), search=Search(GUIDE), fetch=READ)
    assert "Model chưa trả lời được" in reply and "https://bao.vn/capcut" in reply
    assert ask("cách dùng", Model()) == ""


def test_other_questions_get_a_straight_answer():
    model = Model("Bản Pro có 100 triệu mục [1].")
    price = {"url": "https://bao.vn/capcut", "title": "CapCut Pro có gì", "snippet": ""}
    reply = ask("bản miễn phí khác gì bản pro", model, search=Search(price), fetch=READ, videos=lambda _q: LESSONS)
    assert "## 📘 CapCut" in reply and "4-8 bước" not in model.asked[0][1] and model.agents == ["research"]


def test_only_the_name_and_the_question_are_searched():
    search = Search()
    ask("cách dùng", Model(), search=search, url="https://www.capcut.com/project/secret-id?token=abc")
    assert search.queries and not any("secret" in q or "token" in q for q in search.queries)


# --------------------------------------------------------------------------- from the pasted link
def link(text, model, fetch, found="## 📘 Cách dùng CapCut"):
    asked = []
    reply = summarize_link(text, fetcher=fetch, llm_factory=model, enabled=True, validator=lambda u: u, guide=lambda *a, **_k: asked.append(a) or found)
    return reply, asked


def closed(category):
    def fetch(_url):
        raise FetchError("x", category=category, status_code=403)
    return fetch


def test_a_closed_or_empty_page_is_not_the_end():
    for fetch in (closed("access_denied"), lambda u: ("ngắn", u, None, [])):
        reply, asked = link(f"{HOME} chỉ tôi cách dùng", Model(), fetch)
        assert "Cách dùng CapCut" in reply and "nơi khác" in reply and asked[0][:2] == (HOME, "chỉ tôi cách dùng")
    assert "dán vào đây" in link(f"{HOME} chỉ tôi cách dùng", Model(), closed("access_denied"), found="")[0]


def test_a_wrong_link_or_a_page_to_sum_up_is_not_looked_up():
    assert link(f"{HOME}/abc cách dùng", Model(), closed("not_found"))[1] == []
    assert link(f"{HOME} tóm tắt", Model(), closed("access_denied"))[1] == [] and link(HOME, Model(), closed("access_denied"))[1] == []


def test_an_advert_leads_to_a_guide_and_a_real_guide_is_answered_at_once():
    page = lambda u: (ADVERT, u, None, [{"url": HOME + "/help", "text": "Help"}])  # noqa: E731
    for says in ("**CapCut**\n\nTHIEU", "Trang không có thông tin về cách này."):
        reply, asked = link(f"{HOME} cách dùng", Model(says), page)
        assert "Cách dùng CapCut" in reply and "THIEU" not in reply and asked[0][3] == [{"url": HOME + "/help", "text": "Help"}]
    reply, asked = link(f"{HOME} cách dùng", Model("**CapCut**\n1. Bấm New."), page)
    assert "1. Bấm New." in reply and not asked
    reply, _asked = link(f"{HOME} cách dùng", Model("THIEU"), page, found="")
    assert "THIEU" not in reply and "chưa tìm được" in reply and "all-in-one" in reply


def test_a_plain_summary_is_as_before():
    model = Model("- Trình dựng video.")
    reply, asked = link(HOME, model, lambda u: (ADVERT, u, None, []))
    assert "Trình dựng video" in reply and not asked and "THIEU" not in model.asked[0][1]
