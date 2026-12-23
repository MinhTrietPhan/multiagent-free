// Chat panel UI (bundled by esbuild into media/chat.js). Talks only to the extension via postMessage.
import MarkdownIt from "markdown-it";

const vscode = acquireVsCodeApi();
const $ = (id) => document.getElementById(id);
const log = $("log");
const input = $("input");
const sendBtn = $("send");
const chips = $("chips");
const suggest = $("suggest");

const state = {
  busy: false,
  commands: [],
  files: null,          // workspace files for @ suggestions (loaded on first @)
  attachments: [],      // {path, name}
  activeFile: null,     // {path, name, lines}
  includeActive: true,
  working: null,        // {el, timer, started}
  suggestions: [],      // current popup items
  selected: 0,
  mode: null,           // "command" | "file"
  cancelling: false,
  last: null,           // the last message sent, for "Thử lại"
};

// ------------------------------------------------------------------ markdown
const md = new MarkdownIt({ html: false, linkify: true, breaks: true, typographer: false });
md.validateLink = (url) => /^(https?:|mailto:)/i.test(url);
const esc = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ICONS = {
  attach: '<path d="m19 11.5-7.2 7.2a4.4 4.4 0 0 1-6.2-6.2l7.4-7.4a2.9 2.9 0 0 1 4.1 4.1l-7.3 7.3a1.4 1.4 0 0 1-2-2l6.6-6.6"/>',
  file: '<path d="M7 4h7l4 4v11a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/><path d="M14 4v4h4"/>',
  copy: '<rect x="9" y="9" width="10" height="10" rx="2"/><path d="M15 9V6.5A1.5 1.5 0 0 0 13.5 5h-7A1.5 1.5 0 0 0 5 6.5v7A1.5 1.5 0 0 0 6.5 15H9"/>',
  insert: '<path d="M5 5v14M10 12h10M15.5 7.5 20 12l-4.5 4.5"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10a5.5 5.5 0 0 1 0 11h-3"/>',
  retry: '<path d="M19 12a7 7 0 1 1-2-4.9"/><path d="M19.5 4v4h-4"/>',
  pen: '<path d="M12 20h8"/><path d="M15.5 4.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4z"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="1.5" fill="currentColor"/>',
  play: '<path d="M8 5.5v13l10.5-6.5z"/>',
  book: '<path d="M5 5.5A1.5 1.5 0 0 1 6.5 4H18v13H6.5A1.5 1.5 0 0 0 5 18.5z"/><path d="M5 18.5A1.5 1.5 0 0 0 6.5 20H18v-3"/>',
  search: '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5"/>',
};
const icon = (name) => `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
const FILE_RE = /^[\w.\/-]*[\w-]\.[A-Za-z0-9]{1,8}(:\d+(-\d+)?)?$/;

const fileLink = (path) => `<code class="file-link" role="link" tabindex="0" data-path="${esc(path)}" title="Mở file">${esc(path)}</code>`;
md.renderer.rules.fence = (tokens, idx) => {
  const token = tokens[idx];
  const lang = (token.info || "").trim().split(/\s+/)[0];
  return `<div class="code"><div class="code-bar"><span>${esc(lang || "code")}</span><span class="code-actions">` +
    `<button class="icon" data-act="copy" title="Sao chép" aria-label="Sao chép đoạn code">${icon("copy")}</button>` +
    `<button class="icon" data-act="insert" title="Chèn vào editor tại con trỏ" aria-label="Chèn vào editor tại con trỏ">${icon("insert")}</button></span></div>` +
    `<pre><code>${esc(token.content.replace(/\n$/, ""))}</code></pre></div>`;
};
md.renderer.rules.code_inline = (tokens, idx) => {
  const text = tokens[idx].content;
  if (FILE_RE.test(text) && text.includes(".") && !/^\d/.test(text)) {
    return fileLink(text);
  }
  return `<code>${esc(text)}</code>`;
};
const defaultLink = md.renderer.rules.link_open || ((tokens, idx, options, env, self) => self.renderToken(tokens, idx, options));
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  tokens[idx].attrSet("title", tokens[idx].attrGet("href") || "");
  return defaultLink(tokens, idx, options, env, self);
};

/** Split an agent reply into the answer and its trailing footer (project/index notes after the last ---). */
function splitFooter(text) {
  const value = String(text || "").trim();
  const at = value.lastIndexOf("\n---\n");
  if (at > 0 && value.length - at < 1500) return [value.slice(0, at).trim(), value.slice(at + 5).trim()];
  return [value, ""];
}

// ------------------------------------------------------------------ messages
function clearEmpty() {
  const empty = log.querySelector(".welcome");
  if (empty) empty.remove();
}

const atEnd = () => log.scrollHeight - log.scrollTop - log.clientHeight < 80;
function scrollDown() {
  log.scrollTop = log.scrollHeight;
}
/** The end of the chat, but never past the beginning of something longer than the panel: it is read from its top. */
function toStart(node) {
  if (node.offsetHeight < log.clientHeight - 50) return scrollDown();
  log.scrollTop += node.getBoundingClientRect().top - log.getBoundingClientRect().top - 10;
}
const showDown = () => { $("down").hidden = atEnd(); };
log.addEventListener("scroll", showDown);
new MutationObserver(showDown).observe(log, { childList: true, subtree: true });          // something new came while reading above
$("down").addEventListener("click", () => log.scrollTo({ top: log.scrollHeight, behavior: "smooth" }));

/** For screen readers: one short sentence about what happened. */
const tell = (text) => { $("said").textContent = String(text || "").replace(/[*`#>|]/g, "").replace(/\s+/g, " ").trim().slice(0, 240); };

/** `follow`: scroll to it (default: only when the user has not scrolled up to read). */
function add(cls, html, follow = atEnd()) {
  clearEmpty();
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerHTML = html;
  log.appendChild(div);
  if (follow) toStart(div);
  return div;
}

const AGENTS = { code: "Code", chat: "Trò chuyện", research: "Tra cứu", qa: "Đọc code", run: "Chạy lệnh", git: "Git", search: "Tìm trong code", data: "Dữ liệu", browse: "Xem trang",
  web: "Làm việc trên web", pc: "Ứng dụng", context: "Tổng hợp dự án", vision: "Đọc ảnh", docs: "Đọc tài liệu", schedule: "Lịch", review: "Xem lại code" };
function agentHeader(agent, models) {
  const model = models && models.length ? `<span class="model">· ${esc(models.join(" → "))}</span>` : "";
  return `<div class="head"><span class="dot"></span><span class="agent">${esc(AGENTS[agent] || "Agent Hub")}</span>${model}</div>`;
}

function userMessage(text, extras) {
  const files = (extras.attachments || []).map((a) => `<span class="chip small">${icon("attach")}${esc(a)}</span>`).join("");
  const ctx = extras.file ? `<span class="chip small ghost">${icon("file")}${esc(extras.file)}${extras.lines ? ":" + esc(extras.lines) : ""}</span>` : "";
  add("user", `<div class="bubble">${text ? md.render(text) : ""}${files || ctx ? `<div class="chips-row">${files}${ctx}</div>` : ""}</div>` +
    (text ? `<div class="foot"><span class="actions"><button class="quiet" data-act="again" title="Đưa câu này xuống ô nhập để sửa rồi gửi lại">${icon("pen")}Sửa lại</button></span></div>` : ""), true)
    .dataset.raw = text || "";
}

/** The answer while it is written; the reply takes its place. */
function showDraft(text) {
  if (!text) {
    log.querySelector(".draft")?.remove();
    if (state.working) state.working.el.hidden = false;
    return;
  }
  const follow = atEnd();
  let node = log.querySelector(".draft");
  if (!node) {
    node = add("reply draft", `<div class="head"><span class="dot"></span><span class="agent">Đang trả lời</span></div><div class="body"></div>`, false);
    if (state.working && state.working.count <= 2) state.working.el.hidden = true;
  }
  node.querySelector(".body").innerHTML = md.render(text);
  if (follow) toStart(node);
}

/** Where the text being written stands on the screen, before it is taken away: the reply goes to the same place. */
const draftTop = () => log.querySelector(".draft .body")?.getBoundingClientRect().top;

function replyMessage(m, was) {
  const [body, footer] = splitFooter(m.text);
  const details = footer ? `<details class="more"><summary>Chi tiết</summary>${md.render(footer)}</details>` : "";
  const undo = m.applied ? `<button class="quiet" data-act="undo">${icon("undo")}Hoàn tác lần sửa này</button>` : "";
  const cost = m.cost ? `<span class="cost">${esc(m.cost)}</span>` : "";
  const node = add("reply", agentHeader(m.agent, m.models) + `<div class="body">${md.render(body)}</div>${details}` +
    `<div class="foot">${undo}<button class="quiet" data-act="copy-reply" title="Sao chép câu trả lời">${icon("copy")}Sao chép</button>${cost}</div>`, was === undefined ? undefined : false);
  node.dataset.raw = m.text;
  if (was !== undefined) log.scrollTop += node.querySelector(".body").getBoundingClientRect().top - was;
}

// Progress: every stage the agent reports becomes a step on a small timeline (done steps keep their duration).
// When the turn ends the timeline folds into one line ("4 bước · 12s") that can be opened again.
const secs = (ms) => {
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
};

function startWorking(text) {
  if (!state.working) {
    const el = add("steps", `<button class="steps-summary" aria-expanded="false" hidden></button><ol class="steps-list"></ol>`, true);
    const started = Date.now();
    const timer = setInterval(() => {
      const live = el.querySelector("li.live .t");
      if (live) live.textContent = secs(Date.now() - state.working.stepStarted);
    }, 1000);
    state.working = { el, timer, started, stepStarted: started, count: 0 };
    addStep(text || "Đang xử lý…");
  } else if (text) {
    const follow = atEnd();
    addStep(text);
    if (follow) scrollDown();
  }
}

function addStep(text) {
  const w = state.working;
  const list = w.el.querySelector(".steps-list");
  const live = list.querySelector("li.live");
  const clean = String(text).replace(/^[…\s]+|[…\s]+$/g, "") || "Đang xử lý";
  if (live) {
    if (live.dataset.text === clean) return;
    if (w.count === 1 && live.dataset.text === "Đang xử lý") {          // placeholder: replace, do not keep
      live.dataset.text = clean;
      live.querySelector(".s").textContent = clean;
      return;
    }
    live.classList.replace("live", "done");
    live.querySelector(".s").classList.remove("live-text");
    live.querySelector(".t").textContent = secs(Date.now() - w.stepStarted);
  }
  const li = document.createElement("li");
  li.className = "live";
  li.dataset.text = clean;
  li.innerHTML = `<span class="s live-text">${esc(clean)}</span><span class="t"></span>`;
  list.appendChild(li);
  w.stepStarted = Date.now();
  w.count += 1;
}

function stopWorking(stopped = state.cancelling) {
  if (!state.working) return;
  const w = state.working;
  clearInterval(w.timer);
  state.working = null;
  log.querySelector(".draft")?.remove();
  w.el.hidden = false;
  const live = w.el.querySelector("li.live");
  if (live) {
    live.classList.replace("live", stopped ? "stopped" : "done");
    live.querySelector(".s").classList.remove("live-text");
    live.querySelector(".t").textContent = secs(Date.now() - w.stepStarted);
  }
  const total = Date.now() - w.started;
  const steps = w.el.querySelectorAll("li").length;
  if (steps <= 2 && !stopped) {                                       // nothing to look back at
    w.el.remove();
    return;
  }
  const summary = w.el.querySelector(".steps-summary");
  summary.textContent = `${stopped ? "Đã dừng · " : ""}${steps} bước · ${secs(total)}`;
  summary.hidden = false;
  w.el.classList.add("collapsed");
  summary.addEventListener("click", () => summary.setAttribute("aria-expanded", String(w.el.classList.toggle("open"))));
}

function disableQuestions() {
  log.querySelectorAll(".question button").forEach((b) => (b.disabled = true));
  log.querySelectorAll(".question").forEach((q) => q.classList.add("done"));
}

function button(label, onClick, cls) {
  const b = document.createElement("button");
  b.textContent = label;
  if (cls) b.className = cls;
  b.addEventListener("click", onClick);
  return b;
}

function answer(text) {
  disableQuestions();
  vscode.postMessage({ type: "answer", text });
}

/** The agent's suggestion of something to remember: nothing is saved until "Lưu" is clicked. */
function memoryOffer(m) {
  const follow = atEnd();
  const div = add("memory-offer", `<div class="q-title">Nhớ điều này cho lần sau?</div>` +
    `<div class="memory-text">«${esc(m.text)}»</div><div class="hint">Lưu vào ${esc(m.where)}</div>`);
  div.dataset.id = m.id;
  const row = document.createElement("div");
  row.className = "q-actions";
  const decide = (accept) => {
    row.querySelectorAll("button").forEach((b) => (b.disabled = true));
    vscode.postMessage({ type: "memory", id: m.id, accept });
  };
  row.appendChild(button("Lưu", () => decide(true), "primary"));
  row.appendChild(button("Bỏ qua", () => decide(false)));
  div.appendChild(row);
  if (follow) scrollDown();
}

/** "• server · tool\n  {args}" lines of an MCP tool question → markdown list with the arguments as code. */
function toolCalls(text) {
  const out = [];
  for (const line of text.split("\n").slice(1)) {
    if (line.startsWith("• ")) out.push(`- **${line.slice(2)}**`);
    else if (line.startsWith("  ") && out.length) out.push(`  \`${line.trim().replace(/`/g, "'")}\``);
  }
  return out.join("\n");
}

function questionMessage(q) {
  const follow = atEnd();
  disableQuestions();
  let html;
  if (q.kind === "approval" && q.changes && q.changes.length) {
    const files = q.changes.map((c) =>
      `<li>${fileLink(c.path)} ` +
      (c.action === "create" ? `<span class="tag new">mới</span>` : `<span class="add">+${c.added}</span> <span class="del">−${c.removed}</span>`) + `</li>`).join("");
    const title = q.new_project
      ? `Code Agent đề xuất tạo dự án mới (${q.changes.length} file)<div class="q-path">${esc(q.root || "")}</div>`
      : `Code Agent đề xuất sửa ${q.changes.length} file`;
    html = `<div class="q-title">${title}</div><ul class="files">${files}</ul>` +
      `<details class="more"><summary>Kế hoạch và diff dạng chữ</summary>${md.render(q.text)}</details>`;
  } else if (q.kind === "command") {
    html = `<div class="q-title">Agent muốn chạy lệnh</div>${md.render(q.text.replace(/^⚙️ Agent muốn chạy lệnh[^\n]*\n?/, ""))}`;
  } else if (q.kind === "tool") {
    html = `<div class="q-title">Agent muốn dùng tool MCP</div>${md.render(toolCalls(q.text))}`;
  } else if (q.kind === "agent_question") {
    html = `<div class="q-title">Code Agent hỏi bạn</div>${md.render(q.text.replace(/^CODE AGENT hỏi bạn[^\n]*\n?/, ""))}`;
  } else if (q.kind === "folder") {
    const body = q.text.replace(/^🔐 Cho phép Agent Hub làm việc trong thư mục/, "Cho phép Agent Hub làm việc trong thư mục")
      .replace(/\n\s*y = cho phép[^\n]*$/, "");                                   // the buttons say it
    html = `<div class="q-title">Cho phép làm việc trong thư mục mới?</div>${md.render(body)}`;
  } else if (q.kind === "plan") {
    html = `<div class="q-title">Kế hoạch của Code Agent</div>${md.render(q.text.replace(/^📋 KẾ HOẠCH[^\n]*\n?/, ""))}`;
  } else {
    html = md.render(q.text);
  }
  const div = add("question", html, false);
  const row = document.createElement("div");
  row.className = "q-actions";
  if (q.kind === "approval") {
    if (q.changes && q.changes.length) row.appendChild(button("Xem diff", () => vscode.postMessage({ type: "showDiff" })));
    row.appendChild(button("Duyệt và ghi", () => answer("y"), "primary"));
    row.appendChild(button("Huỷ", () => answer("n")));
  } else if (q.kind === "command") {
    row.appendChild(button("Cho phép", () => answer("y"), "primary"));
    row.appendChild(button("Bỏ qua", () => answer("n")));
  } else if (q.kind === "folder") {
    row.appendChild(button("Cho phép", () => answer("y"), "primary"));
    row.appendChild(button("Không", () => answer("n")));
  } else if (q.kind === "tool") {
    row.appendChild(button("Cho phép", () => answer("y"), "primary"));
    row.appendChild(button("Luôn cho phép", () => answer("a")));
    row.appendChild(button("Bỏ qua", () => answer("n")));
  } else if (q.kind === "choice") {
    (q.options || []).forEach((o) => row.appendChild(button(`${o.answer}. ${o.label.split(" — ")[0]}`, () => answer(o.answer))));
    row.appendChild(button("Huỷ", () => answer("0")));
  } else if (q.kind === "menu") {
    [["1", "map"], ["2", "balanced"], ["3", "full"]].forEach(([n, label]) => row.appendChild(button(`${n} · ${label}`, () => answer(n))));
  } else if (q.kind === "agent_question") {
    row.appendChild(button("Dừng (giữ phần đã làm)", () => answer("dừng")));
  } else if (q.kind === "web") {
    row.appendChild(button("Đồng ý", () => answer("y"), "primary"));
    row.appendChild(button("Không", () => answer("n")));
  } else if (q.kind === "web_hand") {
    row.appendChild(button("Mở cửa sổ", () => answer("mở")));
    row.appendChild(button("Xong", () => answer("xong"), "primary"));
    row.appendChild(button("Dừng", () => answer("dừng")));
  } else if (q.kind === "web_ask") {
    row.appendChild(button("Dừng", () => answer("dừng")));
  } else if (q.kind === "plan") {
    row.appendChild(button("Làm theo kế hoạch", () => answer("y"), "primary"));
    row.appendChild(button("Huỷ", () => answer("n")));
  }
  if (row.children.length) div.appendChild(row);
  const hint = document.createElement("div");
  hint.className = "hint";
  hint.textContent = "Hoặc gõ câu trả lời bên dưới.";
  div.appendChild(hint);
  if (follow) toStart(div);
}

function welcome() {
  log.innerHTML = `<div class="welcome">
    <h2 class="w-title">Hôm nay bạn muốn làm gì?</h2>
    <div class="w-sub">Hỏi về code, tra cứu, hoặc nhờ sửa file (bạn duyệt trước khi ghi). Gõ <code>/</code> để xem lệnh, <code>@</code> để đính kèm file.</div>
    <div class="w-examples">
      <button data-fill="Giải thích file đang mở làm gì">${icon("book")}Giải thích file đang mở</button>
      <button data-fill="/code ">${icon("pen")}Sửa hoặc thêm tính năng</button>
      <button data-fill="/review">${icon("check")}Xem lại thay đổi chưa commit</button>
      <button data-fill="/run test">${icon("play")}Chạy test của dự án</button>
      <button data-fill="/research ">${icon("search")}Tra cứu một chủ đề</button>
    </div></div>`;
}

// ------------------------------------------------------------------ composer: chips
function renderChips() {
  chips.innerHTML = "";
  sendBtn.classList.toggle("empty", !input.value.trim() && !state.attachments.length);
  if (state.activeFile) {
    const a = state.activeFile;
    const chip = document.createElement("button");
    chip.className = "chip" + (state.includeActive ? "" : " off");
    chip.setAttribute("aria-pressed", String(state.includeActive));
    chip.title = state.includeActive ? "Đang gửi kèm file đang mở (bấm để tắt)" : "Không gửi kèm file đang mở (bấm để bật)";
    chip.innerHTML = `${icon("file")}<span>${esc(a.name)}${a.lines ? ":" + esc(a.lines) : ""}</span>`;
    chip.addEventListener("click", () => {
      state.includeActive = !state.includeActive;
      renderChips();
      chips.querySelector("button").focus();
    });
    chips.appendChild(chip);
  }
  state.attachments.forEach((att, i) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.title = att.path;
    chip.innerHTML = `${icon("attach")}<span>${esc(att.name)}</span><button class="x" title="Bỏ" aria-label="Bỏ ${esc(att.name)}">${icon("close")}</button>`;
    chip.querySelector(".x").addEventListener("click", () => {
      state.attachments.splice(i, 1);
      renderChips();
    });
    chips.appendChild(chip);
  });
}

function attach(files) {
  for (const f of files) {
    if (!state.attachments.some((a) => a.path === f.path)) state.attachments.push(f);
  }
  renderChips();
  input.focus();
}

// ------------------------------------------------------------------ composer: suggestions
function caretToken() {
  const before = input.value.slice(0, input.selectionStart);
  const command = /^\/(\S*)$/.exec(before);
  if (command) return { mode: "command", query: command[1].toLowerCase(), start: 0 };
  const file = /(^|\s)@([^\s@]*)$/.exec(before);
  if (file) return { mode: "file", query: file[2].toLowerCase(), start: before.length - file[2].length - 1 };
  return null;
}

function updateSuggestions() {
  const token = caretToken();
  if (!token) return closeSuggestions();
  let items = [];
  if (token.mode === "command") {
    const q = token.query;
    items = state.commands
      .filter((c) => (q ? c.name.startsWith(q) : !c.hidden) || (q.length > 1 && c.description.toLowerCase().includes(q)))
      .sort((a, b) => Number(a.kind !== "agent") - Number(b.kind !== "agent") || Number(!a.name.startsWith(q)) - Number(!b.name.startsWith(q)));
  } else {
    if (state.files === null) {
      state.files = [];
      vscode.postMessage({ type: "listFiles" });
    }
    const q = token.query;
    items = state.files
      .map((f) => {
        const rel = f.rel.toLowerCase();
        const base = rel.slice(rel.lastIndexOf("/") + 1);
        const score = !q ? 2 : base.startsWith(q) ? 0 : base.includes(q) ? 1 : rel.includes(q) ? 2 : -1;
        return { f, score };
      })
      .filter((x) => x.score >= 0)
      .sort((a, b) => a.score - b.score || a.f.rel.length - b.f.rel.length)
      .slice(0, 12)
      .map((x) => x.f);
  }
  state.mode = token.mode;
  state.suggestions = items;
  state.selected = 0;
  renderSuggestions(token);
}

function renderSuggestions(token) {
  if (!state.suggestions.length) {
    suggest.hidden = false;
    suggest.innerHTML = `<div class="s-empty">${token.mode === "file" ? (state.files && state.files.length ? "Không có file khớp" : "Đang tải danh sách file…") : "Không có lệnh khớp"}</div>`;
    return;
  }
  suggest.hidden = false;
  suggest.innerHTML = "";
  let group = null;
  state.suggestions.forEach((item, i) => {
    if (state.mode === "command" && item.kind !== group) {
      group = item.kind;
      const h = document.createElement("div");
      h.className = "s-group";
      h.textContent = group === "agent" ? "Agent" : "Lệnh";
      suggest.appendChild(h);
    }
    const row = document.createElement("div");
    row.className = "s-item" + (i === state.selected ? " active" : "");
    row.id = `s-${i}`;
    row.setAttribute("role", "option");
    row.setAttribute("aria-selected", String(i === state.selected));
    if (state.mode === "command") {
      row.innerHTML = `<span class="s-name">/${esc(item.name)}</span>${item.usage ? `<span class="s-usage">${esc(item.usage)}</span>` : ""}<span class="s-desc">${esc(item.description)}</span>`;
    } else {
      const slash = item.rel.lastIndexOf("/");
      row.innerHTML = `<span class="s-name">${esc(item.rel.slice(slash + 1))}</span><span class="s-desc">${esc(slash > 0 ? item.rel.slice(0, slash) : "")}</span>`;
    }
    row.addEventListener("mousedown", (e) => {
      e.preventDefault();
      choose(i);
    });
    suggest.appendChild(row);
  });
  const active = suggest.querySelector(".s-item.active");
  if (active) {
    active.scrollIntoView({ block: "nearest" });
    input.setAttribute("aria-activedescendant", active.id);
  }
}

function closeSuggestions() {
  suggest.hidden = true;
  input.removeAttribute("aria-activedescendant");
  state.suggestions = [];
  state.mode = null;
}

function choose(index) {
  const item = state.suggestions[index];
  const token = caretToken();
  if (!item || !token) return closeSuggestions();
  const after = input.value.slice(input.selectionStart);
  if (state.mode === "command") {
    if (item.client) {
      input.value = "";
      closeSuggestions();
      if (item.name === "new") vscode.postMessage({ type: "newChat" });
      if (item.name === "settings") vscode.postMessage({ type: "openSettings" });
      return;
    }
    input.value = `/${item.name} ` + after.replace(/^\S*\s?/, "");
    input.setSelectionRange(item.name.length + 2, item.name.length + 2);
  } else {
    const before = input.value.slice(0, token.start);
    input.value = before + after;
    input.setSelectionRange(before.length, before.length);
    attach([{ path: item.path, name: item.rel.slice(item.rel.lastIndexOf("/") + 1) }]);
  }
  closeSuggestions();
  autosize();
  input.focus();
}

// ------------------------------------------------------------------ composer: input
function autosize() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 220) + "px";
  sendBtn.classList.toggle("empty", !input.value.trim() && !state.attachments.length);
  vscode.setState({ text: input.value });          // what was typed is still there after the window was reloaded
}

function setBusy(value) {
  state.busy = value;
  sendBtn.classList.toggle("stop", value);
  sendBtn.disabled = false;
  sendBtn.innerHTML = icon(value ? "stop" : "up");
  sendBtn.title = value ? "Dừng agent (Esc)" : "Gửi (Enter)";
  sendBtn.setAttribute("aria-label", sendBtn.title);
  $("tip").textContent = value ? "Esc để dừng · Enter gửi gợi ý" : "Enter gửi · Shift+Enter xuống dòng";
  input.placeholder = value ? "Gợi ý cho agent (vd: lỗi nằm ở hàm update)…" : "Hỏi, hoặc /code để sửa code…";
}

function cancelRun() {
  if (!state.busy) return;
  sendBtn.disabled = true;
  state.cancelling = true;
  const live = state.working?.el.querySelector("li.live .s");
  if (live) live.textContent = "Đang dừng…";
  vscode.postMessage({ type: "cancel" });
}

function submit() {
  const text = input.value.trim();
  if (state.busy) {
    // the agent is working: what you type now is a hint it reads before its next step (no new request)
    if (!text || state.cancelling) return;
    vscode.postMessage({ type: "hint", text: text.replace(/^\/hint\s*/i, "") });
    input.value = "";
    autosize();
    closeSuggestions();
    return;
  }
  if (!text && !state.attachments.length) return;
  if (text === "/new" || text === "/clear") {
    input.value = "";
    vscode.postMessage({ type: "newChat" });
    return;
  }
  state.last = { type: "send", text, includeFile: state.includeActive, attachments: state.attachments.map((a) => a.path) };
  vscode.postMessage(state.last);
  input.value = "";
  state.attachments = [];
  renderChips();
  autosize();
  closeSuggestions();
}

input.addEventListener("input", () => {
  autosize();
  updateSuggestions();
});
input.addEventListener("click", updateSuggestions);
input.addEventListener("blur", () => setTimeout(closeSuggestions, 150));
input.addEventListener("keydown", (e) => {
  if (!suggest.hidden && state.suggestions.length) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n = state.suggestions.length;
      state.selected = (state.selected + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
      renderSuggestions(caretToken() || { mode: state.mode });
      return;
    }
    if (e.key === "Enter" || e.key === "Tab") {
      e.preventDefault();
      choose(state.selected);
      return;
    }
  }
  if (e.key === "Escape" && !suggest.hidden) {
    e.preventDefault();
    closeSuggestions();
    return;
  }
  if (e.key === "Escape" && state.busy) {
    e.preventDefault();
    cancelRun();
    return;
  }
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    submit();
  }
});
input.addEventListener("paste", (e) => {
  const items = [...(e.clipboardData?.items || [])].filter((i) => i.type.startsWith("image/"));
  if (!items.length) return;
  e.preventDefault();
  for (const item of items) {
    const blob = item.getAsFile();
    if (!blob) continue;
    const reader = new FileReader();
    reader.onload = () => vscode.postMessage({ type: "pasteImage", dataUrl: reader.result, mime: item.type });
    reader.readAsDataURL(blob);
  }
});

const composer = $("composer");
composer.addEventListener("dragover", (e) => {
  e.preventDefault();
  composer.classList.add("drop");
});
composer.addEventListener("dragleave", () => composer.classList.remove("drop"));
composer.addEventListener("drop", (e) => {
  e.preventDefault();
  composer.classList.remove("drop");
  const uris = (e.dataTransfer?.getData("text/uri-list") || "").split(/\r?\n/).filter((u) => u && !u.startsWith("#"));
  if (uris.length) vscode.postMessage({ type: "dropUris", uris });
});

sendBtn.addEventListener("click", () => (state.busy ? cancelRun() : submit()));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && state.busy && document.activeElement !== input) cancelRun();
});
$("attach").addEventListener("click", () => vscode.postMessage({ type: "pickFiles" }));
$("mention").addEventListener("click", () => {
  const pos = input.selectionStart;
  const before = input.value.slice(0, pos);
  const pad = before && !/\s$/.test(before) ? " " : "";
  input.value = before + pad + "@" + input.value.slice(pos);
  input.setSelectionRange(pos + pad.length + 1, pos + pad.length + 1);
  input.focus();
  updateSuggestions();
});
$("slash").addEventListener("click", () => {
  if (!input.value.startsWith("/")) input.value = "/" + input.value;
  input.setSelectionRange(1, 1);
  input.focus();
  updateSuggestions();
});

// clicks inside messages: copy/insert code, open file links, undo, example prompts
log.addEventListener("click", (e) => {
  const target = e.target.closest("[data-act], .file-link, [data-fill]");
  if (!target) return;
  if (target.dataset.fill !== undefined) {
    input.value = target.dataset.fill;
    autosize();
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
    updateSuggestions();
    return;
  }
  if (target.dataset.act === "again") {
    input.value = target.closest(".msg").dataset.raw;
    autosize();
    input.focus();
    return;
  }
  if (target.dataset.act === "retry") {
    target.remove();
    if (state.last && !state.busy) vscode.postMessage(state.last);
    return;
  }
  if (target.classList.contains("file-link")) {
    vscode.postMessage({ type: "openFile", path: target.dataset.path });
    return;
  }
  const act = target.dataset.act;
  if (act === "copy" || act === "insert") {
    const code = target.closest(".code").querySelector("code").textContent;
    vscode.postMessage({ type: act, text: code });
    if (act === "copy") flash(target);
  } else if (act === "copy-reply") {
    vscode.postMessage({ type: "copy", text: target.closest(".msg").dataset.raw || "" });
    flash(target);
  } else if (act === "undo") {
    vscode.postMessage({ type: "send", text: "/undo", includeFile: false, attachments: [] });
  }
});

log.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.classList.contains("file-link")) e.target.click();
});

function flash(el) {
  if (el.dataset.busy) return;
  const old = el.innerHTML;
  el.dataset.busy = "1";
  el.innerHTML = icon("check") + (el.textContent.trim() ? "Đã chép" : "");
  tell("Đã chép.");
  setTimeout(() => {
    el.innerHTML = old;
    delete el.dataset.busy;
  }, 1200);
}

// ------------------------------------------------------------------ messages from the extension
window.addEventListener("message", ({ data: m }) => {
  switch (m.type) {
    case "busy":
      setBusy(m.value);
      if (m.value) startWorking();
      else stopWorking();
      sendBtn.disabled = false;
      if (!m.value) state.cancelling = false;
      break;
    case "user":
      userMessage(m.text, m);
      break;
    case "answered": {
      disableQuestions();
      const short = { y: "Đồng ý", n: "Không", a: "Luôn cho phép", "0": "Huỷ" }[String(m.text).trim().toLowerCase()];
      if (short || String(m.text).trim().length <= 3) add("answer", `↳ ${esc(short || m.text)}`);
      else add("user", `<div class="bubble">${md.render(m.text)}</div>`);
      break;
    }
    case "progress":
      startWorking(m.text);
      break;
    case "draft":
      showDraft(m.text);
      break;
    case "reply": {
      const was = draftTop();
      stopWorking();
      disableQuestions();
      replyMessage(m, was);
      tell(`Agent Hub trả lời: ${m.text}`);
      break;
    }
    case "question":
      stopWorking();
      questionMessage(m);
      tell(m.changes?.length ? `Bản sửa ${m.changes.length} file đang chờ bạn duyệt.` : `Agent hỏi bạn: ${m.text}`);
      break;
    case "memory_offer":
      memoryOffer(m);
      break;
    case "memoryDone": {
      const card = log.querySelector(`.memory-offer[data-id="${CSS.escape(m.id)}"]`);
      if (card) {
        card.classList.add("done");
        card.querySelector(".q-actions").remove();
        card.querySelector(".hint").textContent = m.text;
      } else add("note", esc(m.text));
      break;
    }
    case "dismissed":
      disableQuestions();
      add("note", esc(m.text));
      break;
    case "hintSent":
      add("answer", `↳ Gợi ý: ${esc(m.hint)}<span> · ${esc(m.text)}</span>`);
      break;
    case "error":
      stopWorking();
      if (/^(⏹|Đã dừng)/.test(m.message)) add("note", esc(m.message.replace(/^⏹\s*/, "")));
      else add("error", `<div class="head err"><span class="agent">Có lỗi</span></div><div class="body">${md.render(m.message)}</div>` +
        (state.last ? `<div class="q-actions"><button data-act="retry">${icon("retry")}Thử lại</button></div>` : ""));
      tell(m.message);
      break;
    case "history":
      log.innerHTML = "";
      if (!m.items.length) welcome();
      m.items.forEach((item) => (item.role === "user"
        ? userMessage(item.content, {})
        : replyMessage({ agent: item.agent || "hub", text: item.content })));
      break;
    case "clear":
      welcome();
      state.attachments = [];
      renderChips();
      break;
    case "commands":
      state.commands = m.items;
      break;
    case "files":
      state.files = m.items;
      if (state.mode === "file") updateSuggestions();
      break;
    case "attached":
      attach(m.files);
      break;
    case "activeFile":
      state.activeFile = m.file;
      renderChips();
      break;
    case "focus":
      input.focus();
      break;
  }
});

document.querySelectorAll("[data-icon]").forEach((node) => { node.innerHTML = icon(node.dataset.icon); });
welcome();
input.value = vscode.getState()?.text || "";
autosize();
renderChips();
vscode.postMessage({ type: "ready" });
