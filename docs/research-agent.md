[← Mục lục tài liệu](README.md)

# Research Agent

Research chạy như một người tra cứu: **lập kế hoạch → tìm → đọc & ghi chú → (tìm tiếp phần còn thiếu / mở link trong trang) → trả lời có trích dẫn**. Vòng lặp và ngân sách là Python; Gemini chỉ lập kế hoạch, đọc và viết câu trả lời.

- **Ba loại yêu cầu** (`intent`), Python tự nhận ra:
  - `answer`: mọi câu hỏi không phải tin tức, như so sánh, giá, thông số, cách làm, giải thích, tài liệu. Không giới hạn độ mới trừ khi câu có "hôm nay/tuần này/mới nhất…".
  - `digest`: tổng hợp tin ("tin AI hôm nay", "bản tin công nghệ"), mặc định 7 ngày gần nhất.
  - `verify`: kiểm chứng ("có thật không", "tin đồn", "fact check"), trả về **Kết luận** kèm nguồn.
- **Planner** (`HUB_RESEARCH_PLANNER=auto`):
  - Tin tức ngắn được **Python lập kế hoạch** (0 request), tìm theo chủ đề ("AI") chứ không theo vỏ câu ("tin … hôm nay").
  - Câu hỏi, kiểm chứng, câu hỏi tiếp và `deep` gọi Gemini để viết **câu hỏi độc lập** (hiểu được "thế còn giá của nó?" nhờ 4 lượt hội thoại gần nhất), 2–4 truy vấn (tiếng Anh cho chủ đề kỹ thuật), **từ khoá cả tiếng Việt và tiếng Anh**, domain ưu tiên và `recency_days`.
  - Domain chỉ để cộng điểm, **không chặn** nguồn khác. LLM lỗi hoặc hết quota thì dùng kế hoạch Python, research vẫn chạy.
  - Chat chuyển việc sang research (`handoff`) kèm `task` là câu hỏi đã viết lại đầy đủ.
- **Search** (gộp, dedup theo URL; một backend lỗi thì các backend khác vẫn chạy):
  - **Brave / Tavily**: có `BRAVE_API_KEY` / `TAVILY_API_KEY` thì tự dùng trước. **Nên đặt một trong hai**: DuckDuckGo (`ddgs`) hay trả link hỏng hoặc rỗng.
  - `ddgs` (web + news, vùng theo ngôn ngữ câu hỏi), **Wikipedia** và **Hacker News** (API miễn phí, chỉ cho câu hỏi; tắt bằng `HUB_RESEARCH_WIKI/HN=false`).
  - **Stack Overflow** (API miễn phí, không cần key, 300 lượt/ngày): chỉ cho câu hỏi lập trình và thông báo lỗi, kể cả hỏi bằng tiếng Việt (chỉ các từ kỹ thuật được gửi đi, vd `pydantic v2 dict`). Trang SO chặn bot (403) nên câu hỏi, câu trả lời được chấp nhận và các câu trả lời nhiều điểm nhất được đọc qua API. Tắt bằng `HUB_RESEARCH_SO=false`. Hữu ích khi DDGS trả rỗng (thường gặp với câu kỹ thuật) và cho công cụ `research` của Code Agent.
  - **GitHub** (không cần key): câu hỏi về framework, thư viện thì lấy danh sách repo nhiều sao nhất. Tắt bằng `HUB_RESEARCH_GITHUB=false`.
  - **PyPI và npm** (không cần key): câu hỏi nêu tên thư viện thì lấy địa chỉ tài liệu chính thức ở đó và đọc trước tiên. Chỉ tên thư viện được gửi đi. Tắt bằng `HUB_RESEARCH_PACKAGES=false`.
  - RSS báo Việt chỉ nhận bài trùng đủ từ khoá (1 từ với câu 1–2 từ, 2 từ với câu 3–4 từ, nửa số từ với câu dài hơn), để câu hỏi kỹ thuật không bị trả về tin không liên quan.
  - **Google News RSS** (`when:Nd` theo độ mới) và **RSS báo Việt**: dùng cho tin tức; câu hỏi chỉ dùng khi web có quá ít kết quả.
- **Yêu cầu về nguồn được giữ và được đếm bằng code** ([wishes.py](../src/hub/agents/research/wishes.py)): «lấy nguồn chính thức» thì ưu tiên trang của chính hãng; «từ 10 website khác nhau» thì mỗi website một trang. Không đạt thì cuối câu trả lời có dòng ⚠️ nói rõ thiếu gì.
- **Lưu thành file**: thêm «rồi lưu ra file word» (hoặc excel, md, txt) vào câu hỏi; mặc định để trong Documents.
- **Lọc trước khi tải**: kết quả phải chứa từ chủ đề của chính câu hỏi, hoặc ≥2 từ khoá của planner. Một từ chung chung như "python" không đủ để kéo bài lạc đề vào.
- **Fetch**: chỉ HTTP(S), chặn localhost/IP nội bộ, giới hạn redirect, timeout, 2 MB/trang.
  - Trafilatura trích nội dung **giữ bảng** (markdown). **PDF** đọc bằng pypdf (≤15 MB, 60 trang). Lưu tới 150 link ra của mỗi trang để bước đọc chọn mở tiếp.
  - Playwright là fallback cho trang render JS và cho link Google News (chờ chuyển hướng tới bài gốc).
  - **Hỏi cách dùng một ứng dụng** ([howto.py](../src/hub/agents/research/howto.py)): dán link kèm "chỉ tôi cách dùng", "cách thêm phụ đề". Trang có các bước thì trả lời ngay (1 request). Trang chỉ quảng cáo, chặn bot hoặc không có chữ thì hub tự mở trung tâm trợ giúp của ứng dụng, tìm bài viết, viết các bước kèm nguồn; vẫn thiếu thì Gemini xem 1-2 video YouTube hướng dẫn, dài tối đa 25 phút (tổng 1-4 request, khoảng 10-30 giây). Chỉ tên ứng dụng và câu hỏi được đem đi tìm, không gửi cả link. Không xem được phần sau đăng nhập.
  - **Trang khó đọc bằng HTML được đọc qua dữ liệu công khai của chính trang đó** ([collectors/sites.py](../src/hub/agents/research/collectors/sites.py), 0 request, không cần key):

    | Trang | Đọc được gì |
    |---|---|
    | YouTube (`watch`, `youtu.be`, `shorts`) | Gemini [xem thẳng video](viec-hang-ngay.md#xem-video). Không xem được (riêng tư, hết hạn mức) thì đọc tiêu đề, kênh, độ dài, ngày đăng, lượt xem, mô tả đầy đủ và nói rõ điều đó |
    | GitHub | Repo (mô tả, sao, ngôn ngữ, README), issue/PR kèm bình luận, file (`blob/…`). Hỏi về cấu trúc, kiến trúc, ưu nhược điểm thì đọc cây file và các file code chính (1 request, [repo.py](../src/hub/agents/research/repo.py)) |
    | X / Twitter | Nội dung bài đăng, tác giả, ngày (qua oEmbed; trả lời cần đăng nhập) |
    | Reddit | Bài và bình luận nổi bật (qua `.json`); Reddit chặn nhiều mạng khi chưa đăng nhập, khi đó hub báo rõ |
    | Stack Overflow | Câu hỏi và các câu trả lời tốt nhất (qua API) |
    | Bài báo PubMed Central, PubMed, Europe PMC | Tiêu đề, tác giả, tạp chí, năm, tóm tắt; **toàn văn** nếu bài mở (open access), bỏ phần tài liệu tham khảo. Đọc qua API của Europe PMC vì trang PMC trả 403 cho chương trình. API này hay chậm (~20 giây cho toàn văn); khi nó treo, hub thử lại một lần, nếu vẫn không được thì dùng tóm tắt và không lưu cache bản thiếu đó |

    Nhiều video YouTube **không cho tải phụ đề** khi chưa đăng nhập: YouTube đòi một mã chống bot mà hub không lách. Khi đó Gemini tóm tắt dựa trên tiêu đề và mô tả, và câu trả lời nói rõ điều đó.
  - **Trang chống bot (CAPTCHA)**: chỉ coi là tường chặn khi trang ít chữ và có dấu hiệu rõ ("Verify you are human", Cloudflare…) hoặc chữ "captcha" ở tiêu đề/nội dung hiển thị. Trang chỉ nhúng script reCAPTCHA (YouTube, cửa hàng, form bình luận) vẫn đọc được. Trang nghi là tường chặn được mở thử một lần bằng Playwright (nếu đã cài): vẫn là tường chặn thì bỏ qua và ghi nhớ domain trong lượt đó. **Hub không giải hay vượt CAPTCHA.** Wikipedia được tải bằng User-Agent bot trung thực.
  - Đọc link lỗi thì hub báo bằng một câu tiếng Việt kèm cách xử lý (vd "trang bắt xác minh chống bot… copy nội dung rồi dán vào đây", "giới hạn truy cập, thử lại sau vài phút"), không còn mã lỗi tiếng Anh.
  - Tối đa 30k ký tự/trang (`HUB_RESEARCH_CONTENT_CHARS`).
- **Bước đọc** (Gemini, 1 request/vòng; câu hỏi thường ≤2 vòng, kiểm chứng 1, tin tức 0; `deep`: 4/3/2):
  - Đọc các trang mới (câu mở đầu + câu khớp từ khoá + dòng bảng) và **ghi chú sự kiện kèm số trang**.
  - Đánh giá **đã đủ để trả lời chưa** (cần ghi chú từ ≥2 trang), **còn thiếu gì**, đề xuất ≤2 truy vấn mới và ≤3 link trong trang cần mở (docs, bảng giá, PDF, nguồn gốc).
  - Lỗi bước đọc thì pipeline quay về luật dừng Python, research vẫn chạy.
- **Ranking**: relevance, độ mới, uy tín nguồn, xác nhận chéo, độ đầy đủ. Trọng số theo intent: câu hỏi không có mốc thời gian thì bỏ yếu tố độ mới. Trang chính chủ (tên miền chứa tên sản phẩm), docs, `.gov`, `.edu`, Wikipedia, GitHub, StackOverflow được cộng điểm uy tín.
- **Điều kiện dừng**: bước đọc báo đủ, hoặc sàn Python (`digest` ≥5 câu chuyện từ ≥2 domain; `verify` ≥2 nguồn độc lập; `answer` ≥3 trang từ ≥2 site) khi không còn việc dở, hoặc hết vòng/trang/thời gian.
- **Synthesis** (Gemini, 1 request):
  - Mọi loại yêu cầu đều có **câu trả lời trực tiếp có trích dẫn** `[n]`: câu hỏi được trả lời bằng markdown (bảng so sánh, các bước), kiểm chứng có "Kết luận:", tin tức có phần tổng quan.
  - Model nhận ghi chú của bước đọc cùng nội dung trang (câu hỏi 3,5k ký tự/trang, 42k tổng; tin tức 1,2k/16k; `deep` ×1,5).
  - **Không gửi URL cho model.** Mỗi trang được đánh số `[i]`, Python gắn lại URL thật và đánh số lại trích dẫn. Trang nào được trích dẫn đều có trong danh sách nguồn.
  - LLM lỗi thì trích **2 câu hoàn chỉnh** mỗi nguồn, không cắt giữa câu.
- **Report** (≤7000 ký tự): câu hỏi có "Trả lời" + "Nguồn"; tin tức có "Tổng quan" + "Tin chính". Cuối báo cáo: phần còn thiếu, trang không đọc được, số trang/vòng/ghi chú/link đã mở/lần gọi LLM, lý do dừng. Đặt `HUB_RESEARCH_DEBUG=true` để xem truy vấn, ghi chú và link từng vòng.
- **Cache mạng**: trang đã tải lưu 24 giờ, kết quả tìm kiếm 30 phút.
- **Trả lời ngắn, nguồn xem sau:** câu đầu là đáp án, độ dài theo lời bạn hỏi ("ngắn gọn" ~80 từ, thường ~130, "chi tiết" hoặc `deep` ~500). Nguồn chỉ hiện một dòng; bấm **📚 Xem thêm nguồn** hoặc gõ `/sources` để xem từng trang, link và số liệu tìm kiếm (0 request, giữ 30 lần gần nhất). `HUB_RESEARCH_DEBUG=true` hiện báo cáo đầy đủ như cũ.
- **Chế độ sâu** `/research deep <câu hỏi>` (hoặc `sâu <câu hỏi>`): luôn dùng kế hoạch Gemini, thêm 3 vòng, 10 trang, nhiều bước đọc hơn và ngân sách trả lời ×1,5.

Chi phí (request Gemini):

- Tin tức ngắn: **1** (chỉ tổng hợp), 0 nếu trúng cache.
- Câu hỏi: 3–4 (kế hoạch + 1–2 lần đọc + trả lời). Kiểm chứng: 3.
- `deep`: tối đa 6.
- `HUB_RESEARCH_LLM=false`: thuần Python (0 request), vẫn tìm, lọc, xếp hạng và trích câu từ nguồn, nhưng không có bước đọc và câu trả lời viết lại.

```env
HUB_RESEARCH_LLM=true
HUB_RESEARCH_PLANNER=auto
BRAVE_API_KEY=
TAVILY_API_KEY=
HUB_RESEARCH_SEARCH_BACKENDS=ddgs,rss,vnrss
HUB_RESEARCH_WIKI=true
HUB_RESEARCH_HN=true
HUB_RESEARCH_FETCH_CACHE_TTL=86400
HUB_RESEARCH_SEARCH_CACHE_TTL=1800
HUB_MODEL_RESEARCH=
HUB_RESEARCH_VN_FEEDS=https://vnexpress.net/rss/so-hoa.rss,https://thanhnien.vn/rss/cong-nghe.rss,https://vietnamnet.vn/rss/cong-nghe.rss
HUB_RESEARCH_MAX_SEARCH_ROUNDS=3
HUB_RESEARCH_PAGES_PER_ROUND=4
HUB_RESEARCH_MAX_PAGES=12
HUB_RESEARCH_RESULTS_PER_QUERY=12
HUB_RESEARCH_MIN_ITEMS=5
HUB_RESEARCH_MAX_PER_DOMAIN=2
HUB_RESEARCH_CONTENT_CHARS=30000
HUB_RESEARCH_REPORT_CHARS=7000
HUB_RESEARCH_DEEP_EXTRA_ROUNDS=3
HUB_RESEARCH_DEEP_EXTRA_PAGES=10
HUB_RESEARCH_DEADLINE_SECONDS=90
HUB_RESEARCH_DEBUG=false
```

**Tóm tắt link:** câu có `https://…` (không có `deep`) không chạy tìm kiếm mà tải đúng trang đó (cùng lớp chặn localhost/IP nội bộ và cache 24 giờ), giữ câu mở đầu và các câu khớp câu hỏi (`HUB_LINK_CHARS`, mặc định 12000 ký tự; PDF cũng đọc được), rồi gọi Gemini **1 lần**. Gemini chỉ thấy domain, không thấy URL. LLM tắt hoặc lỗi thì trả về các câu đầu của bài.

`benchmarks/README.md` mô tả cách tạo bộ nhãn tay để đánh giá chất lượng báo cáo (độ liên quan, trùng lặp, độ phủ nguồn).
