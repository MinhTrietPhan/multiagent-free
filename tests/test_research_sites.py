"""Sites whose HTML says little (YouTube, GitHub, X, Reddit), the anti-bot check, and failure messages.
No network: every reader gets fake fetchers."""
import json

import pytest

from hub.agents.research.collectors import fetch as rf
from hub.agents.research.collectors import sites
from hub.agents.research.collectors.fetch import FetchError, describe_failure
from hub.agents.research.link import summarize_link


class Response:
    def __init__(self, text="", headers=None):
        self.text = text
        self.headers = headers or {"Content-Type": "text/plain"}


def watch_page(player: dict) -> str:
    # The real page also carries a reCAPTCHA key: it must not be mistaken for an anti-bot wall.
    return ('<html><head><title>Video - YouTube</title><script>var ytcfg={"RECAPTCHA_V3_SITEKEY":"x"};</script>'
            "<script>var ytInitialPlayerResponse = " + json.dumps(player) + ";var meta = {};</script></head>"
            "<body></body></html>")


PLAYER = {
    "playabilityStatus": {"status": "OK"},
    "videoDetails": {"title": "Nếu IQ tăng gấp đôi", "author": "Não To", "lengthSeconds": "1987",
                     "viewCount": "163409", "shortDescription": "Thứ Hai: 100. Thứ Ba: 200. Rồi 400, 800…"},
    "microformat": {"playerMicroformatRenderer": {"publishDate": "2026-11-07", "category": "Education"}},
    "captions": {"playerCaptionsTracklistRenderer": {"captionTracks": [
        {"baseUrl": "https://www.youtube.com/api/timedtext?v=abc&lang=en", "languageCode": "en", "kind": "asr"},
        {"baseUrl": "https://www.youtube.com/api/timedtext?v=abc&lang=vi", "languageCode": "vi"},
    ]}},
}


# ----------------------------------------------------------------------------- YouTube
@pytest.mark.parametrize("url, video", [
    ("https://www.youtube.com/watch?v=4VUVDjKB3ck", "4VUVDjKB3ck"),
    ("https://youtu.be/4VUVDjKB3ck?t=30", "4VUVDjKB3ck"),
    ("https://m.youtube.com/watch?feature=share&v=4VUVDjKB3ck", "4VUVDjKB3ck"),
    ("https://www.youtube.com/shorts/4VUVDjKB3ck", "4VUVDjKB3ck"),
    ("https://www.youtube.com/@naoto", None),
    ("https://example.com/watch?v=4VUVDjKB3ck", None),
])
def test_youtube_ids(url, video):
    assert sites.youtube_id(url) == video


def test_youtube_reads_details_description_and_human_captions():
    asked = []

    def get(url, **_kwargs):
        asked.append(url)
        return Response(json.dumps({"events": [{"segs": [{"utf8": "Xin chào"}]}, {"segs": [{"utf8": " các bạn"}]}]}))

    text, url, published = sites.read_youtube("https://youtu.be/4VUVDjKB3ck",
                                              page_fetcher=lambda u: (watch_page(PLAYER), u), get=get)
    assert url == "https://www.youtube.com/watch?v=4VUVDjKB3ck" and published == "2026-11-07"
    for part in ("Video YouTube: Nếu IQ tăng gấp đôi", "Kênh: Não To", "Độ dài: 33:07", "Lượt xem: 163.409",
                 "Thứ Hai: 100", "Lời trong video (phụ đề vi)", "Xin chào các bạn"):
        assert part in text
    assert "lang=vi" in asked[0] and "fmt=json3" in asked[0]      # written captions beat auto-generated ones


def test_youtube_without_downloadable_captions_says_so():
    text, _url, _ = sites.read_youtube("https://www.youtube.com/watch?v=4VUVDjKB3ck",
                                       page_fetcher=lambda u: (watch_page(PLAYER), u), get=lambda *a, **k: Response(""))
    assert "Thứ Hai: 100" in text
    assert "YouTube không cho tải bằng HTTP thường" in text


def test_youtube_falls_back_to_oembed(monkeypatch):
    monkeypatch.setattr(sites, "_json", lambda url, **kw: {"title": "Tiêu đề", "author_name": "Kênh A"})
    text, _url, _ = sites.read_youtube("https://youtu.be/4VUVDjKB3ck", page_fetcher=lambda u: ("<html></html>", u))
    assert "Video YouTube: Tiêu đề" in text and "Kênh: Kênh A" in text


# ----------------------------------------------------------------------------- GitHub
@pytest.mark.parametrize("url, target", [
    ("https://github.com/psf/requests", ("repo", "psf", "requests")),
    ("https://github.com/psf/requests.git", ("repo", "psf", "requests")),
    ("https://github.com/psf/requests/issues/6000", ("issue", "psf", "requests", "6000")),
    ("https://github.com/psf/requests/pull/12", ("issue", "psf", "requests", "12")),
    ("https://github.com/psf/requests/blob/main/src/requests/api.py",
     ("file", "psf", "requests", "main", "src/requests/api.py")),
    ("https://github.com/settings/profile", None),
    ("https://github.com/psf/requests/actions", None),
])
def test_github_targets(url, target):
    assert sites.github_target(url) == target


def test_github_repo_issue_and_file():
    def api(path, **_kwargs):
        if path == "/repos/psf/requests":
            return {"full_name": "psf/requests", "description": "HTTP for humans", "stargazers_count": 52000,
                    "language": "Python", "html_url": "https://github.com/psf/requests"}
        if path.endswith("/issues/7"):
            return {"title": "Lỗi timeout", "state": "open", "user": {"login": "an"}, "comments": 1,
                    "body": "Gọi get() bị treo", "pull_request": {}}
        if path.endswith("/issues/7/comments"):
            return [{"user": {"login": "binh"}, "body": "Đặt timeout=5"}]
        raise AssertionError(path)

    text, _url, _ = sites.read_github("https://github.com/psf/requests", api=api, readme=lambda o, n: "# Requests")
    assert "Repo GitHub: psf/requests" in text and "Sao: 52.000" in text and "README:\n# Requests" in text
    text, _url, _ = sites.read_github("https://github.com/psf/requests/pull/7", api=api)
    assert "Pull request GitHub psf/requests#7: Lỗi timeout" in text and "— binh:\nĐặt timeout=5" in text
    text, _url, _ = sites.read_github("https://github.com/psf/requests/blob/main/a.py", api=api,
                                      file=lambda o, n, ref, path: "print(1)")
    assert text.startswith("File a.py trong psf/requests (main)") and "print(1)" in text


# ----------------------------------------------------------------------------- X and Reddit
def test_x_post_through_oembed():
    html = ('<blockquote class="twitter-tweet"><p lang="vi" dir="ltr">Xin chào<br>thế giới &amp; bạn</p>'
            '&mdash; An (@an) <a href="https://x.com/an/status/1">May 1, 2026</a></blockquote>')
    asked = {}

    def get_json(url, params=None, **_kwargs):
        asked.update(params)
        return {"author_name": "An", "html": html}

    text, url, _ = sites.read_x("https://twitter.com/an/status/1?s=20", get_json=get_json)
    assert url == "https://x.com/an/status/1" and asked["url"] == url
    assert "Xin chào\nthế giới & bạn" in text and "Ngày: May 1, 2026" in text


def test_reddit_post_and_comments_or_a_clear_refusal():
    listing = [{"data": {"children": [{"data": {"subreddit": "Python", "title": "Hỏi về asyncio", "author": "an",
                                                "score": 10, "num_comments": 2, "selftext": "Nên dùng gì?",
                                                "created_utc": 1700000000}}]}},
               {"data": {"children": [{"kind": "t1", "data": {"author": "binh", "score": 5, "body": "Dùng trio"}}]}}]
    text, url, published = sites.read_reddit("https://old.reddit.com/r/Python/comments/abc123/hoi/",
                                             get_json=lambda *a, **k: listing)
    assert url == "https://www.reddit.com/r/Python/comments/abc123/hoi"
    assert "Hỏi về asyncio" in text and "Nên dùng gì?" in text and "binh (5 điểm): Dùng trio" in text
    assert published.startswith("2023-11-14")

    def refused(*_a, **_k):
        raise FetchError("HTTP 403", category="access_denied", status_code=403)

    with pytest.raises(FetchError) as caught:
        sites.read_reddit("https://www.reddit.com/r/Python/comments/abc123/", get_json=refused)
    assert caught.value.category == "login_required"
    assert "cần đăng nhập" in describe_failure(caught.value, "https://www.reddit.com/r/x")


def test_other_urls_go_to_the_normal_fetch():
    assert rf.read_known_site("https://example.com/news/1") is None
    assert not sites.is_known_site("https://example.com/news/1")


# ----------------------------------------------------------------------------- anti-bot check
def test_recaptcha_script_on_a_js_page_is_not_a_wall():
    page = "<html><head><title>Shop</title><script>var k='RECAPTCHA_V3_SITEKEY'; loadCaptcha()</script></head></html>"
    assert not rf._challenge_page(page, rf._extract_text(page))
    wall = "<html><head><title>Captcha</title></head><body>Please solve this.</body></html>"
    assert rf._challenge_page(wall, rf._extract_text(wall))


def test_suspected_wall_gets_one_look_in_a_browser(monkeypatch):
    wall = "<html><body>Checking your browser before accessing</body></html>"
    monkeypatch.setattr(rf, "fetch_raw", lambda url, **kw: (wall.encode(), url, "text/html", "utf-8"))
    monkeypatch.setenv("HUB_RESEARCH_BROWSER_FALLBACK", "true")
    monkeypatch.setattr(rf, "_fetch_with_browser", lambda url: ("real article " * 30, url))
    text, _url, _published, _links = rf.fetch_page("https://example.com/a")
    assert text.startswith("real article")

    def still_walled(url):
        raise FetchError("still a wall", category="access_challenge")

    monkeypatch.setattr(rf, "_fetch_with_browser", still_walled)
    with pytest.raises(FetchError) as caught:
        rf.fetch_page("https://example.com/a")
    assert caught.value.category == "access_challenge"


# ----------------------------------------------------------------------------- messages
def test_failures_become_sentences_with_a_way_out():
    def blocked(url):
        raise FetchError("Access challenge detected", category="access_challenge")

    reply = summarize_link("https://shop.example.com/item tóm tắt", fetcher=blocked, validator=lambda u: u)
    assert "shop.example.com bắt xác minh chống bot" in reply and "dán vào đây" in reply
    assert "access_challenge" not in reply
    assert "HTTP 403" in describe_failure(FetchError("x", category="access_denied", status_code=403), "https://a.vn")
    assert "Thử lại sau vài phút" in describe_failure(FetchError("x", category="rate_limited"), "https://a.vn")


def test_a_short_tweet_is_still_content():
    reply = summarize_link("https://x.com/an/status/1", fetcher=lambda u: ("Bài đăng X của An\n\nXin chào", u, None),
                           validator=lambda u: u, enabled=False)
    assert "Xin chào" in reply and "không có nội dung chữ" not in reply


# ----------------------------------------------------------------------------- scientific papers
JATS = b"""<article><front><journal-meta><journal-title-group><journal-title>PeerJ Computer Science</journal-title>
</journal-title-group></journal-meta><article-meta><title-group><article-title>Bearing <italic>fault</italic> diagnosis
</article-title></title-group><contrib-group><contrib contrib-type="author"><name><surname>Wei</surname>
<given-names>Lunpan</given-names></name></contrib></contrib-group><pub-date><year>2024</year></pub-date>
<abstract><p>We convert signals to images. Accuracy reaches 99.3%.</p></abstract></article-meta></front>
<body><sec><title>Introduction</title><p>Bearings fail <xref>[1]</xref> often.</p>
<sec><title>Method</title><p>Energy is <inline-formula><tex-math>E=mc^2</tex-math></inline-formula> here.</p>
<table-wrap><label>Table 1</label><caption><p>Accuracy per model</p></caption><table><tr><td>99.3</td></tr></table>
</table-wrap></sec></sec><sec><title>Supplemental Information</title><p>Raw data.</p></sec></body>
<back><ref-list><ref>Some reference</ref></ref-list></back></article>"""

RECORD = {"resultList": {"result": [{"title": "Bearing fault diagnosis.", "authorString": "Wei L.", "pubYear": "2024",
                                     "pmid": "38259879", "pmcid": "PMC10803066", "doi": "10.7717/peerj-cs.1807",
                                     "isOpenAccess": "Y", "abstractText": "We convert <b>signals</b> to images.",
                                     "firstPublicationDate": "2024-01-18"}]}}


@pytest.mark.parametrize("url, ident", [
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC10803066/", ("pmc", "PMC10803066")),
    ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC10803066/", ("pmc", "PMC10803066")),
    ("https://europepmc.org/article/PMC/PMC10803066", ("pmc", "PMC10803066")),
    ("https://europepmc.org/article/MED/38259879", ("pmid", "38259879")),
    ("https://pubmed.ncbi.nlm.nih.gov/38259879/", ("pmid", "38259879")),
    ("https://www.ncbi.nlm.nih.gov/books/NBK1/", None),
    ("https://pubmed.ncbi.nlm.nih.gov/?term=bearing", None),
])
def test_paper_ids(url, ident):
    assert sites.paper_id(url) == ident


def test_pmc_paper_full_text_without_references_or_supplements():
    text, url, published = sites.read_paper("https://pmc.ncbi.nlm.nih.gov/articles/PMC10803066/",
                                            get_json=lambda u, **k: RECORD, fulltext=lambda pmcid: JATS)
    assert url == "https://pmc.ncbi.nlm.nih.gov/articles/PMC10803066/" and published == "2024-01-18"
    for part in ("Bài báo khoa học: Bearing fault diagnosis", "Tác giả: Lunpan Wei", "Tạp chí: PeerJ Computer Science",
                 "PMID 38259879", "Accuracy reaches 99.3%", "## Introduction", "Bearings fail [1] often.",
                 "### Method", "Energy is [công thức] here.", "[Table 1: Accuracy per model]"):
        assert part in text
    assert "E=mc^2" not in text and "Raw data" not in text and "Some reference" not in text
    assert not sites.is_temporary(text)


def test_pubmed_paper_without_open_full_text_gives_the_abstract():
    record = {"resultList": {"result": [{**RECORD["resultList"]["result"][0], "pmcid": None, "isOpenAccess": "N"}]}}

    def no_fulltext(_pmcid):
        raise AssertionError("closed papers have no full text to ask for")

    text, url, _ = sites.read_paper("https://pubmed.ncbi.nlm.nih.gov/38259879/", get_json=lambda u, **k: record,
                                    fulltext=no_fulltext)
    assert url == "https://pubmed.ncbi.nlm.nih.gov/38259879/"
    assert "We convert signals to images." in text and "không có toàn văn mở" in text


def test_slow_full_text_gets_one_long_wait_then_is_marked_temporary(monkeypatch):
    calls = []

    def slow(*_args, **_kwargs):
        calls.append(1)
        raise FetchError("timed out", category="network_error")

    monkeypatch.setattr(sites, "_get", slow)
    text, _url, _ = sites.read_paper("https://pmc.ncbi.nlm.nih.gov/articles/PMC10803066/",
                                     get_json=lambda u, **k: RECORD)
    assert len(calls) == 1
    assert "Accuracy" not in text and "We convert signals to images." in text and sites.is_temporary(text)

    from hub.agents.research.controller.pipeline import CachedFetcher

    class Store(dict):
        def get(self, key):
            return dict.get(self, key)

        def set(self, key, value, ttl):
            self[key] = value

    store = Store()
    CachedFetcher(lambda u: (text, u, None, []), 3600, cache=store)("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/")
    assert not store                                    # a degraded answer is not kept for 24 h


def test_paper_link_is_known_and_a_dead_service_says_so():
    assert sites.is_known_site("https://pmc.ncbi.nlm.nih.gov/articles/PMC10803066/")

    def down(*_a, **_k):
        raise FetchError("timed out", category="network_error")

    with pytest.raises(FetchError) as caught:
        sites.read_paper("https://pubmed.ncbi.nlm.nih.gov/38259879/", get_json=down, openalex=down)
    assert caught.value.category == "network_error"


def test_hanging_europe_pmc_is_retried_then_openalex_fills_in():
    tries = []

    def hangs(*_a, **_k):
        tries.append(1)
        raise FetchError("timed out", category="network_error")

    work = {"title": "Bearing fault diagnosis", "publication_year": 2024, "publication_date": "2024-01-18",
            "authorships": [{"author": {"display_name": "Lunpan Wei"}}],
            "primary_location": {"source": {"display_name": "PeerJ Computer Science"}},
            "abstract_inverted_index": {"images.": [3], "We": [0], "convert": [1], "signals": [2]},
            "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/38259879", "doi": "https://doi.org/10.7717/x"},
            "open_access": {"is_oa": False}}

    def openalex_json(url, **_k):
        assert url == "https://api.openalex.org/works/pmid:38259879"
        return work

    original = sites._json
    sites._json = openalex_json
    try:
        text, _url, published = sites.read_paper("https://pubmed.ncbi.nlm.nih.gov/38259879/", get_json=hangs)
    finally:
        sites._json = original
    assert len(tries) == sites.RECORD_TRIES
    for part in ("Bài báo khoa học: Bearing fault diagnosis", "Tác giả: Lunpan Wei", "Tạp chí: PeerJ Computer Science",
                 "PMID 38259879", "DOI 10.7717/x", "We convert signals images."):
        assert part in text
    assert published == "2024-01-18"
