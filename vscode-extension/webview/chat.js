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
};

// ------------------------------------------------------------------ markdown
const md = new MarkdownIt({ html: false, linkify: true, breaks: true, typographer: false });
md.validateLink = (url) => /^(https?:|mailto:)/i.test(url);
const esc = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const FILE_RE = /^[\w.\/-]*[\w-]\.[A-Za-z0-9]{1,8}(:\d+(-\d+)?)?$/;

md.renderer.rules.fence = (tokens, idx) => {
  const token = tokens[idx];
  const lang = (token.info || "").trim().split(/\s+/)[0];
  return `<div class="code"><div class="code-bar"><span>${esc(lang || "code")}</span><span class="code-actions">` +
    `<button class="icon" data-act="copy" title="Sao chép">⧉</button>` +
    `<button class="icon" data-act="insert" title="Chèn vào editor tại con trỏ">⤵</button></span></div>` +
    `<pre><code>${esc(token.content.replace(/\n$/, ""))}</code></pre></div>`;
};
md.renderer.rules.code_inline = (tokens, idx) => {
  const text = tokens[idx].content;
  if (FILE_RE.test(text) && text.includes(".") && !/^\d/.test(text)) {
    return `<code class="file-link" data-path="${esc(text)}" title="Mở file">${esc(text)}</code>`;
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

function scrollDown() {
  log.scrollTop = log.scrollHeight;
}

function add(cls, html) {
  clearEmpty();
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerHTML = html;
  log.appendChild(div);
  scrollDown();
  return div;
}

function agentHeader(agent, models) {
  const model = models && models.length ? `<span class="model">· ${esc(models.join(" → "))}</span>` : "";
  return `<div class="head"><span class="dot"></span><span class="agent">${esc(agent || "hub")}</span>${model}</div>`;
}

function userMessage(text, extras) {
  const files = (extras.attachments || []).map((a) => `<span class="chip small">📎 ${esc(a)}</span>`).join("");
  const ctx = extras.file ? `<span class="chip small ghost">📄 ${esc(extras.file)}${extras.lines ? ":" + esc(extras.lines) : ""}</span>` : "";
  add("user", `<div class="bubble">${text ? md.render(text) : ""}${files || ctx ? `<div class="chips-row">${files}${ctx}</div>` : ""}</div>`);
}

function replyMessage(m) {
  const [body, footer] = splitFooter(m.text);
  const details = footer ? `<details class="more"><summary>Chi tiết</summary>${md.render(footer)}</details>` : "";
  const undo = m.applied ? `<button class="link" data-act="undo">↶ Hoàn tác lần sửa này</button>` : "";
  const cost = m.cost ? `<span class="cost">${esc(m.cost)}</span>` : "";
  add("reply", agentHeader(m.agent, m.models) + `<div class="body">${md.render(body)}</div>${details}` +
    `<div class="foot">${cost}<span class="actions">${undo}<button class="icon" data-act="copy-reply" title="Sao chép câu trả lời">⧉</button></span></div>`)
    .dataset.raw = m.text;
}

// Progress: every stage the agent reports becomes a step on a small timeline (done steps keep their duration).
// When the turn ends the timeline folds into one line ("4 bước · 12s") that can be opened again.
const secs = (ms) => {
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
};

function startWorking(text) {
  if (!state.working) {
    const el = add("steps", `<div class="steps-summary" hidden></div><ol class="steps-list"></ol>`);
    const started = Date.now();
    const timer = setInterval(() => {
      const live = el.querySelector("li.live .t");
      if (live) live.textContent = secs(Date.now() - state.working.stepStarted);
    }, 1000);
    state.working = { el, timer, started, stepStarted: started, count: 0 };
    addStep(text || "Đang xử lý…");
  } else if (text) {
    addStep(text);
  }
  scrollDown();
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
  const live = w.el.querySelector("li.live");
  if (live) {
    live.classList.replace("live", stopped ? "stopped" : "done");
    live.querySelector(".s").classList.remove("live-text");
    live.querySelector(".t").textContent = secs(Date.now() - w.stepStarted);
  }
  const total = Date.now() - w.started;
  const steps = w.el.querySelectorAll("li").length;
  if (steps <= 1 && total < 1500 && !stopped) {                       // instant answer: no timeline needed
    w.el.remove();
    return;
  }
  const summary = w.el.querySelector(".steps-summary");
  summary.textContent = `${stopped ? "Đã dừng · " : ""}${steps} bước · ${secs(total)}`;
  summary.hidden = false;
  w.el.classList.add("collapsed");
  summary.addEventListener("click", () => w.el.classList.toggle("open"));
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
  const div = add("memory-offer", `<div class="q-title">💡 Nên nhớ điều này?</div>` +
    `<div class="memory-text">«${esc(m.text)}»</div><div class="hint">Lưu vào ${esc(m.where)}</div>`);
  div.dataset.id = m.id;
  const row = document.createElement("div");
  row.className = "q-actions";
  const decide = (accept) => {
    row.querySelectorAll("button").forEach((b) => (b.disabled = true));
    vscode.postMessage({ type: "memory", id: m.id, accept });
  };
  row.appendChild(button("💾 Lưu", () => decide(true), "primary"));
  row.appendChild(button("Bỏ qua", () => decide(false)));
  div.appendChild(row);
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
  disableQuestions();
  let html;
  if (q.kind === "approval" && q.changes && q.changes.length) {
    const files = q.changes.map((c) =>
      `<li><code class="file-link" data-path="${esc(c.path)}">${esc(c.path)}</code> ` +
      (c.action === "create" ? `<span class="tag new">mới</span>` : `<span class="add">+${c.added}</span> <span class="del">−${c.removed}</span>`) + `</li>`).join("");
    const title = q.new_project
      ? `Code Agent đề xuất tạo dự án mới (${q.changes.length} file)<div class="q-path">📁 ${esc(q.root || "")}</div>`
      : `Code Agent đề xuất sửa ${q.changes.length} file`;
    html = `<div class="q-title">${title}</div><ul class="files">${files}</ul>` +
      `<details class="more"><summary>Kế hoạch và diff dạng chữ</summary>${md.render(q.text)}</details>`;
  } else if (q.kind === "command") {
    html = `<div class="q-title">⚙️ Agent muốn chạy lệnh</div>${md.render(q.text.replace(/^⚙️ Agent muốn chạy lệnh[^\n]*\n?/, ""))}`;
  } else if (q.kind === "tool") {
    html = `<div class="q-title">🔌 Agent muốn dùng tool MCP</div>${md.render(toolCalls(q.text))}`;
  } else if (q.kind === "agent_question") {
    html = `<div class="q-title">Code Agent hỏi bạn</div>${md.render(q.text.replace(/^CODE AGENT hỏi bạn[^\n]*\n?/, ""))}`;
  } else if (q.kind === "folder") {
    const body = q.text.replace(/^🔐 Cho phép Agent Hub làm việc trong thư mục/, "Cho phép Agent Hub làm việc trong thư mục")
      .replace(/\n\s*y = cho phép[^\n]*$/, "");                                   // the buttons say it
    html = `<div class="q-title">🔐 Cho phép thư mục mới</div>${md.render(body)}`;
  } else if (q.kind === "plan") {
    html = `<div class="q-title">📋 Kế hoạch của Code Agent</div>${md.render(q.text.replace(/^📋 KẾ HOẠCH[^\n]*\n?/, ""))}`;
  } else {
    html = md.render(q.text);
  }
  const div = add("question", html);
  const row = document.createElement("div");
  row.className = "q-actions";
  if (q.kind === "approval") {
    if (q.changes && q.changes.length) row.appendChild(button("Xem diff", () => vscode.postMessage({ type: "showDiff" })));
    row.appendChild(button("✓ Chấp nhận", () => answer("y"), "primary"));
    row.appendChild(button("✕ Từ chối", () => answer("n")));
  } else if (q.kind === "command") {
    row.appendChild(button("▶ Cho phép", () => answer("y"), "primary"));
    row.appendChild(button("Bỏ qua", () => answer("n")));
  } else if (q.kind === "folder") {
    row.appendChild(button("✓ Cho phép", () => answer("y"), "primary"));
    row.appendChild(button("✕ Không", () => answer("n")));
  } else if (q.kind === "tool") {
    row.appendChild(button("▶ Cho phép", () => answer("y"), "primary"));
    row.appendChild(button("✓ Luôn cho phép", () => answer("a")));
    row.appendChild(button("Bỏ qua", () => answer("n")));
  } else if (q.kind === "choice") {
    (q.options || []).forEach((o) => row.appendChild(button(`${o.answer}. ${o.label.split(" — ")[0]}`, () => answer(o.answer))));
    row.appendChild(button("Huỷ", () => answer("0")));
  } else if (q.kind === "menu") {
    [["1", "map"], ["2", "balanced"], ["3", "full"]].forEach(([n, label]) => row.appendChild(button(`${n} · ${label}`, () => answer(n))));
  } else if (q.kind === "agent_question") {
    row.appendChild(button("Dừng (giữ phần đã làm)", () => answer("dừng")));
  } else if (q.kind === "web") {
    row.appendChild(button("✓ Đồng ý", () => answer("y"), "primary"));
    row.appendChild(button("✕ Không", () => answer("n")));
  } else if (q.kind === "web_hand") {
    row.appendChild(button("🖥 Mở cửa sổ", () => answer("mở")));
    row.appendChild(button("✓ Xong", () => answer("xong"), "primary"));
    row.appendChild(button("Dừng", () => answer("dừng")));
  } else if (q.kind === "web_ask") {
    row.appendChild(button("Dừng", () => answer("dừng")));
  } else if (q.kind === "plan") {
    row.appendChild(button("▶ Làm theo kế hoạch", () => answer("y"), "primary"));
    row.appendChild(button("✕ Huỷ", () => answer("n")));
  }
  if (row.children.length) div.appendChild(row);
  const hint = document.createElement("div");
  hint.className = "hint";
  hint.textContent = "Hoặc gõ câu trả lời bên dưới.";
  div.appendChild(hint);
  scrollDown();
}

function welcome() {
  log.innerHTML = `<div class="welcome">
    <div class="w-mark">◆</div>
    <div class="w-title">Agent Hub</div>
    <div class="w-sub">Hỏi về code, tìm trong dự án, research, hoặc <code>/code</code> để sửa file. Gõ <code>/</code> để xem lệnh, <code>@</code> để đính kèm file.</div>
    <div class="w-examples">
      <button data-fill="Giải thích file đang mở làm gì"><span class="ex-icon">?</span>Giải thích file đang mở</button>
      <button data-fill="/code "><span class="ex-icon">✎</span>Sửa hoặc thêm tính năng</button>
      <button data-fill="/review"><span class="ex-icon">✓</span>Review thay đổi chưa commit</button>
      <button data-fill="/run test"><span class="ex-icon">▶</span>Chạy test của dự án</button>
      <button data-fill="/research "><span class="ex-icon">⌕</span>Research một chủ đề</button>
    </div></div>`;
}

// ------------------------------------------------------------------ composer: chips
function renderChips() {
  chips.innerHTML = "";
  sendBtn.classList.toggle("empty", !input.value.trim() && !state.attachments.length);
  if (state.activeFile) {
    const a = state.activeFile;
    const chip = document.createElement("span");
    chip.className = "chip" + (state.includeActive ? "" : " off");
    chip.title = state.includeActive ? "Đang gửi kèm file đang mở (bấm để tắt)" : "Không gửi kèm file đang mở (bấm để bật)";
    chip.textContent = `📄 ${a.name}${a.lines ? ":" + a.lines : ""}`;
    chip.addEventListener("click", () => {
      state.includeActive = !state.includeActive;
      renderChips();
    });
    chips.appendChild(chip);
  }
  state.attachments.forEach((att, i) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.title = att.path;
    chip.innerHTML = `📎 ${esc(att.name)} <button class="x" title="Bỏ">×</button>`;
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
  if (active) active.scrollIntoView({ block: "nearest" });
}

function closeSuggestions() {
  suggest.hidden = true;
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
}

function setBusy(value) {
  state.busy = value;
  sendBtn.classList.toggle("stop", value);
  sendBtn.disabled = false;
  sendBtn.textContent = value ? "■" : "↑";
  sendBtn.title = value ? "Dừng agent (Esc)" : "Gửi (Enter)";
  $("tip").textContent = value ? "Esc để dừng · Enter gửi gợi ý cho agent đang chạy" : "Enter gửi · Shift+Enter xuống dòng";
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
  vscode.postMessage({ type: "send", text, includeFile: state.includeActive, attachments: state.attachments.map((a) => a.path) });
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

function flash(el) {
  const old = el.textContent;
  el.textContent = "✓";
  setTimeout(() => (el.textContent = old), 1000);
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
    case "reply":
      stopWorking();
      disableQuestions();
      replyMessage(m);
      break;
    case "question":
      stopWorking();
      questionMessage(m);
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
      add("answer", `↳ Gợi ý: ${esc(m.hint)} <span class="hint-note">· ${esc(m.text)}</span>`);
      break;
    case "error":
      stopWorking();
      add("error", `<div class="head err"><span class="dot"></span><span class="agent">Lỗi</span></div><div class="body">${md.render(m.message)}</div>`);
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

welcome();
renderChips();
vscode.postMessage({ type: "ready" });
