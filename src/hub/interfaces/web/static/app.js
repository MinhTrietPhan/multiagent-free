/* The chat window. Requests go to POST /api/<method>; what the agents do comes back as events on /events. */
"use strict";

const $ = (id) => document.getElementById(id);
const stream = $("stream"), log = $("log"), input = $("input"), picker = $("picker");
const WINDOW = "w" + Math.random().toString(36).slice(2);
const AGENTS = { code: "Code", chat: "Trò chuyện", research: "Tra cứu", qa: "Đọc code", run: "Chạy lệnh", git: "Git", search: "Tìm trong code", data: "Dữ liệu",
  browse: "Xem trang", web: "Làm việc trên web", pc: "Ứng dụng", task: "Việc trên máy", context: "Tổng hợp dự án", hub: "Agent Hub", vision: "Đọc ảnh", docs: "Đọc tài liệu", schedule: "Lịch" };

const state = {
  chat: "",                 // id of the conversation on screen
  project: null,            // {root, label} of it
  fresh: true,              // nothing was said in it yet
  chats: [], projects: [], only: null,            // the list; only: the project it is limited to ("" = general)
  turns: new Map(),         // request id -> {id, chat, text, files, el, started, steps, question}
  line: [],                 // waiting messages: {id, chat, text, root, files, why, code}
  unread: new Set(), waiting: new Set(),
  files: [],                // attached to the next message
  commands: [], picked: 0, drafts: {},
};

async function api(method, data = {}) {
  const reply = await fetch(`/api/${method}`, { method: "POST", headers: { "Content-Type": "application/json", "X-Agent-Hub": "1" }, body: JSON.stringify(data) });
  const out = await reply.json().catch(() => ({ error: "Agent Hub không trả lời." }));
  if (!reply.ok || out.error) throw new Error(out.error || "Có lỗi.");
  return out;
}
const newId = () => "web-" + (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2, 12));
const el = (cls, html, tag = "div") => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (html !== undefined) node.innerHTML = html;
  return node;
};

// ------------------------------------------------------------------ the scroll
const atEnd = () => log.scrollHeight - log.scrollTop - log.clientHeight < 90;
function toEnd() { log.scrollTop = log.scrollHeight; }
/** The end of the conversation, but never past the beginning of something longer than the window: it is read from its top. */
function toStart(node) {
  if (node.offsetHeight < log.clientHeight - 60) return toEnd();
  log.scrollTop += node.getBoundingClientRect().top - log.getBoundingClientRect().top - 12;
}
function put(node, follow = atEnd()) {
  stream.querySelector(".welcome")?.remove();
  stream.append(node);
  if (follow) toStart(node);
  return node;
}
/** For screen readers: one short sentence about what happened, instead of the whole conversation again. */
const tell = (text) => { $("said").textContent = String(text).replace(/[*`#>|]/g, "").replace(/\s+/g, " ").trim().slice(0, 240); };
const showDown = () => { $("down").hidden = atEnd(); };
log.addEventListener("scroll", showDown);
new MutationObserver(showDown).observe(stream, { childList: true, subtree: true });          // something new came while reading above
$("down").onclick = () => log.scrollTo({ top: log.scrollHeight, behavior: "smooth" });

// ------------------------------------------------------------------ messages
function userView(text, files = []) {
  const names = files.map((f) => `<span class="chip">${icon("file")}${esc(f.name)}</span>`).join("");
  const body = /^\/\S/.test(text) ? `<p><code>${esc(text.split(/\s/)[0])}</code>${esc(text.slice(text.split(/\s/)[0].length))}</p>` : render(text);
  const node = el("msg user", `<div class="bubble">${names ? `<div class="chips">${names}</div>` : ""}${text ? body : ""}</div>` + (text ? `<div class="tools">` +
    `<button class="quiet" data-act="again" title="Đưa câu này xuống ô nhập để sửa rồi gửi lại">${icon("pen")}<span>Sửa lại</span></button>` +
    `<button class="quiet" data-act="copy" title="Sao chép câu này">${icon("copy")}<span>Sao chép</span></button></div>` : ""));
  node.dataset.raw = text;
  return node;
}

function filesView(files = []) {
  return files.map((f) => {
    const url = `/file?path=${encodeURIComponent(f.path)}`;
    if (f.kind === "image") return `<a class="picture" href="${url}" data-act="zoom"><img src="${url}" alt="${esc(f.name)}" loading="lazy"></a>`;
    if (f.kind === "audio") return `<audio controls src="${url}"></audio>`;
    return `<a class="chip" href="${url}" download="${esc(f.name)}">${icon("file")}${esc(f.name)}</a>`;
  }).join("");
}

function replyView(m) {
  let text = String(m.text || "").trim().replace(/^Code Agent: (.)(.*)\nProject: .*/, (_all, first, rest) => `**${first.toUpperCase()}${rest}**`), foot = "";
  const cut = text.lastIndexOf("\n---\n");
  if (cut > 0 && text.length - cut < 1500) [text, foot] = [text.slice(0, cut).trim(), text.slice(cut + 5).trim()];
  const node = el("msg reply", `<div class="who">${esc(AGENTS[m.agent] || "Agent Hub")}</div><div class="body">${render(text)}</div>` +
    `<div class="files">${filesView(m.files)}</div>${foot ? `<details class="more"><summary>Chi tiết</summary><div class="body">${render(foot)}</div></details>` : ""}` +
    `<div class="tools"><button class="quiet" data-act="copy" title="Sao chép câu trả lời">${icon("copy")}<span>Sao chép</span></button>` +
    `${m.applied ? `<button class="quiet" data-act="undo">${icon("undo")}<span>Hoàn tác lần sửa này</span></button>` : ""}<span class="cost">${esc((m.cost || "").replace("🔢 ", ""))}</span></div>`);
  node.dataset.raw = m.text || "";
  const rows = (m.buttons || []).filter((r) => r.length);
  if (rows.length) {
    const box = el("choices");
    rows.flat().forEach(([label, command]) => {
      const b = el("", esc(label.replace(/^[^\p{L}\p{N}«"(/]+/u, "") || label), "button");          // "🕘 Phiên cũ": the pictures are for Telegram
      b.onclick = () => { box.querySelectorAll("button").forEach((x) => { x.disabled = true; }); say(command, [], label); };
      box.append(b);
    });
    node.querySelector(".tools").before(box);
  }
  node.querySelectorAll("img").forEach((img) => img.addEventListener("load", () => { if (log.scrollHeight - log.scrollTop - log.clientHeight < img.height + 160) toEnd(); }));
  return node;
}

function errorView(text, again) {
  if (/^⏹/.test(text)) return noteView("Đã dừng.");
  const node = el("msg error", `<div class="body">${render(text)}</div>`);
  if (again) {
    const b = el("", `${icon("retry")}Thử lại`, "button");
    b.onclick = () => { b.remove(); again(); };
    node.append(b);
  }
  return node;
}
const noteView = (text) => el("msg info", esc(text));

const TITLES = { command: "Agent muốn chạy lệnh trên máy bạn", tool: "Agent muốn dùng công cụ ngoài", folder: "Cho phép làm việc trong thư mục mới?", plan: "Kế hoạch, chờ bạn đồng ý",
  agent_question: "Code Agent hỏi bạn", choice: "Bạn chọn giúp", menu: "Bạn chọn giúp", web: "Xin phép trước khi làm", web_hand: "Cần bạn làm bước này", web_ask: "Agent hỏi bạn" };

function questionView(q) {
  const patch = q.kind === "approval" && q.changes?.length;
  const count = q.changes?.length || 0;
  const title = patch ? (q.new_project ? `Tạo dự án mới, ${count} file` : `Bản sửa ${count} file, chờ bạn duyệt`) : TITLES[q.kind] || "Agent hỏi bạn";
  let text = q.text;
  if (patch) text = approvalText(text);
  else if (q.kind === "choice") text = text.split("\n").filter((l) => !/^\s*\d{1,2}[.)]\s/.test(l) && !/0 để hu/.test(l)).join("\n");
  else text = text.replace(/^(CODE AGENT hỏi bạn|⚙️ Agent muốn chạy lệnh|📋 KẾ HOẠCH|🔌 Agent muốn dùng tool MCP)[^\n]*\n?/, "").replace(/\n\s*(?:Trả lời: )?y = [^\n]*$/, "");
  const node = el(`msg question${patch ? " patch" : ""}`, `<div class="q-title">${esc(title)}</div>${q.root && patch ? `<div class="q-root">${esc(q.root)}</div>` : ""}` +
    `<div class="body">${render(text)}</div>${patch ? changesView(q.changes) : ""}<div class="q-row"></div>`);
  const row = node.querySelector(".q-row");
  (q.answers || []).forEach(([label, answer]) => {
    const no = /^(n|0|dừng)$/.test(answer);
    const b = el(no ? "" : answer === "y" || answer === "xong" ? "primary" : "", esc(patch ? (no ? "Huỷ" : "Duyệt và ghi vào file") : label), "button");
    b.onclick = () => reply(answer, patch ? (no ? "Đã huỷ bản sửa" : "Đã duyệt bản sửa") : label);
    row.append(b);
  });
  if (!["approval", "command", "tool", "folder"].includes(q.kind)) row.append(el("hint", "hoặc gõ câu trả lời bên dưới", "span"));
  return node;
}

function endQuestions(said) {
  stream.querySelectorAll(".question:not(.done)").forEach((q) => {
    q.classList.add("done");
    q.querySelector(".q-row").replaceChildren(...(said ? [el("hint", esc(said), "span")] : []));
    q.querySelectorAll("details").forEach((d) => { d.open = false; });
  });
}

function memoryView(m) {
  const node = el("msg memory", `<div>Nhớ điều này cho lần sau? <b>${esc(m.text)}</b><small>Lưu vào ${esc(m.where)}</small></div><div class="q-row"></div>`);
  const decide = async (accept) => {
    const said = await api("memory", { id: m.id, accept }).catch((e) => ({ text: e.message }));
    node.replaceChildren(el("hint", esc(said.text)));
  };
  const yes = el("primary", "Lưu", "button"), no = el("", "Bỏ qua", "button");
  yes.onclick = () => decide(true);
  no.onclick = () => decide(false);
  node.querySelector(".q-row").append(yes, no);
  return node;
}

function welcome() {
  const where = state.project ? `Đang ở dự án <b>${esc(state.project.label)}</b>.` : "Chọn một dự án để sửa code, hoặc cứ hỏi bất cứ điều gì.";
  const ideas = state.project
    ? [["book", "Giải thích dự án", "Dự án này làm gì, chạy thế nào", "Giải thích dự án này làm gì và chạy thế nào"], ["bug", "Sửa một lỗi", "Tả lỗi bạn gặp, agent tìm và sửa", "/code sửa lỗi "],
      ["plus", "Thêm tính năng", "Xem bản sửa trước khi ghi vào file", "/code thêm "], ["play", "Chạy test", "Chạy bộ kiểm tra của dự án", "/run test"]]
    : [["search", "Tra cứu có nguồn", "Đọc nhiều trang rồi tóm tắt", "/research "], ["music", "Mở nhạc trên máy", "Ví dụ: nhạc lofi trên YouTube", "mở nhạc lofi trên youtube"],
      ["bell", "Nhắc tôi một việc", "Ví dụ: 30 phút nữa nhắc tôi…", "30 phút nữa nhắc tôi "], ["screen", "Máy tính đang thế nào", "Pin, ổ đĩa, cửa sổ đang mở", "/status"]];
  stream.replaceChildren(el("welcome", `<img src="/icon.svg" width="52" height="52" alt=""><h2>Hôm nay bạn muốn làm gì?</h2><p>${where}</p><div class="ideas"></div>`));
  const box = stream.querySelector(".ideas");
  ideas.forEach(([pic, label, about, text]) => {
    const b = el("", `${icon(pic)}<span><b>${esc(label)}</b><small>${esc(about)}</small></span>`, "button");
    b.onclick = () => { input.value = text; typed(); input.focus(); input.setSelectionRange(text.length, text.length); };
    box.append(b);
  });
}

// ------------------------------------------------------------------ work in progress
const clock = (ms) => { const s = Math.max(0, Math.round(ms / 1000)); return s < 60 ? `${s} giây` : `${Math.floor(s / 60)} phút ${s % 60} giây`; };

function workView(turn) {
  const node = el("msg work", `<button class="now" aria-expanded="false" title="Xem từng bước"><span class="spin"></span><span class="step">Đang xử lý</span><span class="time"></span>${icon("chevron")}</button><ol></ol>`);
  node.querySelector(".now").onclick = (e) => e.currentTarget.setAttribute("aria-expanded", String(node.classList.toggle("open")));
  turn.el = node;
  showStep(turn);
  return node;
}

function showStep(turn) {
  if (!turn.el) return;
  const steps = turn.steps;
  turn.el.querySelector(".step").textContent = steps.at(-1) || "Đang xử lý";
  turn.el.classList.toggle("steps", steps.length > 1);
  turn.el.querySelector("ol").innerHTML = steps.slice(0, -1).map((s) => `<li>${esc(s)}</li>`).join("");
}

/** The answer while it is written: under the steps, and in their place when there were hardly any. The reply takes its place. */
function showDraft(turn) {
  if (!turn.el) return;
  if (!turn.draft) {
    turn.draftEl?.remove();
    turn.draftEl = null;
    turn.el.hidden = false;
    return;
  }
  const follow = atEnd();
  if (!turn.draftEl) {
    turn.draftEl = el("msg reply draft", '<div class="who">Đang trả lời</div><div class="body"></div>');
    turn.el.after(turn.draftEl);
    turn.el.hidden = turn.steps.length <= 2;
  }
  turn.draftEl.querySelector(".body").innerHTML = render(turn.draft);
  if (follow) toStart(turn.draftEl);
}

function endWork(turn) {
  if (!turn?.el) return;
  turn.draftEl?.remove();
  turn.draftEl = null;
  turn.draft = "";
  if (turn.steps.length > 2) {
    turn.el.classList.add("over");
    turn.el.classList.remove("open");
    turn.el.querySelector(".now").setAttribute("aria-expanded", "false");
    turn.el.querySelector("ol").innerHTML = turn.steps.map((s) => `<li>${esc(s)}</li>`).join("");
    turn.el.querySelector(".step").textContent = `${turn.steps.length} bước, ${clock(Date.now() - turn.started)}`;
    turn.el.querySelector(".time").textContent = "";
  } else turn.el.remove();
  turn.el = null;
}

setInterval(() => {
  for (const turn of state.turns.values()) if (turn.el) turn.el.querySelector(".time").textContent = clock(Date.now() - turn.started);
}, 1000);

const busyHere = () => [...state.turns.values()].some((t) => t.chat === state.chat);
function showBusy() {
  $("stop").hidden = !busyHere();
  $("send").hidden = busyHere() && !input.value.trim() && !state.files.length;
  $("send").disabled = !input.value.trim() && !state.files.length;
}

// ------------------------------------------------------------------ sending
function begin(chat, text, files, shown = text) {
  const turn = { id: Math.random().toString(36).slice(2), chat, text: shown, files, el: null, started: Date.now(), steps: [], quiet: shown !== text };
  state.turns.set(turn.id, turn);
  if (chat === state.chat) {
    put(turn.quiet ? noteView(shown) : userView(shown, files), true);
    put(workView(turn), true);
  }
  state.fresh = state.fresh && chat !== state.chat;
  if (chat === state.chat) place(chat);
  showBusy();
  drawChats();
  return turn;
}

async function post(method, turn, data) {
  try {
    await api(method, { chat: turn.chat, id: turn.id, ...data });
  } catch (err) {
    onEvent({ type: "error", chat: turn.chat, id: turn.id, message: err.message });
    onEvent({ type: "done", chat: turn.chat, id: turn.id });
  }
}

function say(text, files = [], shown = text) {
  const turn = begin(state.chat, text, files, shown);
  turn.request = text;
  turn.root = state.project?.root || null;
  post("send", turn, { text, root: turn.root, attachments: files.map((f) => f.path) });
}

function reply(answer, label) {
  endQuestions(label);
  state.waiting.delete(state.chat);
  const turn = { id: Math.random().toString(36).slice(2), chat: state.chat, text: label, files: [], el: null, started: Date.now(), steps: [], quiet: true };
  state.turns.set(turn.id, turn);
  put(workView(turn), true);
  showBusy();
  post("answer", turn, { text: answer });
}

function submit() {
  const text = input.value.trim(), files = state.files.filter((f) => f.path);
  if (!text && !files.length) return;
  if (state.files.some((f) => !f.path)) return;                        // still uploading
  input.value = "";
  state.files = [];
  delete state.drafts[state.chat];
  drawChips();
  typed();
  if (/^\/(new|clear)$/.test(text)) return newChat();
  if (/^\/project$/.test(text)) return openPicker();
  if (/^\/settings$/.test(text)) return openSettings();
  say(text, files);
}

function stop() {
  for (const turn of state.turns.values()) if (turn.chat === state.chat) { turn.steps.push("Đang dừng…"); showStep(turn); }
  api("stop").catch((err) => put(errorView(err.message)));
}

// ------------------------------------------------------------------ messages that wait
function drawLine() {
  $("line").replaceChildren(...state.line.filter((w) => w.chat === state.chat).map((w) => {
    const node = el("wait", `<span><b>Chờ tới lượt:</b> ${esc(w.text)}</span>`);
    const add = (label, act) => { const b = el("quiet", esc(label), "button"); b.onclick = act; node.append(b); };
    const drop = () => { state.line = state.line.filter((x) => x !== w); drawLine(); };
    if (w.patch) add("Huỷ bản sửa cũ, làm việc này", () => { state.line = [w, ...state.line.filter((x) => x !== w)]; reply("n", "Đã huỷ bản sửa"); });
    if (w.code) add("Đưa vào việc đang làm", async () => { drop(); const said = await api("hint", { text: w.request }).catch((e) => ({ text: e.message })); put(noteView(said.text)); });
    add("Bỏ", drop);
    return node;
  }));
}

/** Something ended: the first waiting message whose conversation is not asking anything goes next. */
function nextInLine() {
  const next = state.line.find((w) => !state.waiting.has(w.chat));
  if (!next) return drawLine();
  state.line = state.line.filter((w) => w !== next);
  drawLine();
  const turn = { id: Math.random().toString(36).slice(2), chat: next.chat, text: next.text, request: next.request, root: next.root, files: next.files, el: null, started: Date.now(), steps: [], again: true };
  state.turns.set(turn.id, turn);
  if (turn.chat === state.chat) { put(userView(turn.text, turn.files)); put(workView(turn)); }
  showBusy();
  post("send", turn, { text: next.request, root: next.root, attachments: next.files.map((f) => f.path) });
}

function wait(turn, more) {
  state.line[turn.again ? "unshift" : "push"]({ chat: turn.chat, text: turn.text, request: turn.request, root: turn.root, files: turn.files, ...more });
  if (turn.el) {
    turn.el.previousElementSibling?.remove();           // it is shown above the box instead, and here when its turn comes
    turn.el.remove();
    turn.draftEl?.remove();
    turn.el = turn.draftEl = null;
  }
  turn.parked = true;
  drawLine();
}

// ------------------------------------------------------------------ what comes from the hub
function onEvent(m) {
  if (m.type === "ready") return;
  if (m.type === "broken") return void put(errorView(`Agent Hub chưa khởi động được: ${m.message}`));
  if (m.type === "notice") return void put(replyView({ agent: "schedule", text: `**${m.title}**\n\n${m.text}` }));
  let turn = state.turns.get(m.id);
  const here = m.chat === state.chat;
  if (!turn && m.id && !m.beside) {                                      // begun before this window was (re)loaded
    turn = [...state.turns.values()].find((t) => t.unknown && t.chat === m.chat);
    if (turn) {
      state.turns.delete(turn.id);
      if (m.type === "done") {                                           // whatever still runs is asked again
        (here ? openChat(m.chat) : loadChats()).then(nextInLine);
        return;
      }
      turn.id = m.id;
      turn.unknown = false;
      state.turns.set(m.id, turn);
    }
  }
  const show = (node) => { if (here) put(node); else if (m.chat) state.unread.add(m.chat); };
  switch (m.type) {
    case "progress":
      if (turn && turn.steps.at(-1) !== m.text) {
        const follow = atEnd();
        turn.steps.push(String(m.text).replace(/^[…\s]+|[…\s]+$/g, ""));
        showStep(turn);
        if (follow) toEnd();
      }
      break;
    case "draft":
      if (turn) { turn.draft = m.text; showDraft(turn); }
      break;
    case "queued":
      if (turn) wait(turn, { code: m.code });
      break;
    case "goto":
      if (here) {
        endWork(turn);
        openChat(m.to, { project: m.project, keep: true });
      }
      break;
    case "reply": {
      const written = here && turn?.draftEl?.isConnected ? turn.draftEl.lastElementChild.getBoundingClientRect().top : null;          // already being read: it stays where it is
      endWork(turn);
      if (!m.beside) {
        state.waiting.delete(m.chat);
        if (here) endQuestions();
      }
      if (written === null) show(replyView(m));
      else {
        const node = replyView(m);
        node.classList.add("still");
        put(node, false);
        log.scrollTop += node.querySelector(".body").getBoundingClientRect().top - written;
      }
      tell(`${here ? "Agent Hub trả lời" : "Có trả lời ở cuộc trò chuyện khác"}: ${m.text}`);
      break;
    }
    case "question":
      endWork(turn);
      state.waiting.add(m.chat);
      if (["approval", "command"].includes(m.kind)) state.line.filter((w) => w.chat === m.chat).forEach((w) => { w.patch = true; w.code = false; });
      if (here) stream.querySelectorAll(".question:not(.done)").forEach((q) => q.remove());          // the same one, now at the end
      show(questionView(m));
      tell(m.changes?.length ? `Bản sửa ${m.changes.length} file đang chờ bạn duyệt.` : `Agent hỏi bạn: ${m.text}`);
      drawLine();
      break;
    case "dismissed":
      state.waiting.delete(m.chat);
      if (here) endQuestions("Đã bỏ qua");
      break;
    case "memory_offer":
      show(memoryView(m));
      break;
    case "error":
      if (m.later !== undefined && turn) { wait(turn, { patch: true }); break; }
      endWork(turn);
      show(errorView(m.message, turn?.request && here ? () => say(turn.request, turn.files, turn.text) : null));
      tell(/^⏹/.test(m.message) ? "Đã dừng." : `Có lỗi: ${m.message}`);
      break;
    case "done": {
      endWork(turn);
      state.turns.delete(m.id);
      showBusy();
      loadChats();
      if (!turn?.parked && ![...state.turns.values()].some((t) => !t.parked)) nextInLine();
      break;
    }
  }
}

function listen() {
  const events = new EventSource(`/events?window=${WINDOW}`);
  let lost = false;
  events.onmessage = (e) => onEvent(JSON.parse(e.data));
  events.onopen = () => {
    $("offline").hidden = true;
    if (lost) { lost = false; state.turns.clear(); loadChats(); if (!state.fresh) openChat(state.chat); }
  };
  events.onerror = () => { lost = true; $("offline").hidden = false; };
}
addEventListener("pagehide", () => {
  sessionStorage.kept = JSON.stringify({ text: input.value, line: state.line });
  navigator.sendBeacon(`/bye?window=${WINDOW}`);
});
addEventListener("beforeunload", (e) => { if (state.line.length) e.preventDefault(); });          // messages that wait would be lost

// ------------------------------------------------------------------ conversations
const short = (title) => title.replace(/^\/[a-z]+\s+(?=\S)/, "");          // "/code thêm nút" is listed as "thêm nút"
async function loadChats() {
  try {
    const got = await api("chats");
    state.chats = got.chats.map((c) => ({ ...c, title: short(c.title) }));
    state.projects = got.projects;
  } catch { return; }
  drawChats();
}

function age(stamp) {
  const at = stamp ? new Date(stamp.replace(" ", "T") + "Z") : new Date();
  const days = Math.floor((new Date().setHours(0, 0, 0, 0) - new Date(at).setHours(0, 0, 0, 0)) / 864e5);
  return days <= 0 ? "Hôm nay" : days === 1 ? "Hôm qua" : days < 7 ? "7 ngày qua" : days < 30 ? "30 ngày qua" : "Cũ hơn";
}

function drawChats() {
  const list = [{ root: "", label: "Chat chung" }, ...state.projects];
  $("projects").replaceChildren(el("group", "Dự án"), ...list.map((p) => {
    const b = el("row" + (state.only === p.root ? " on" : ""), `${icon(p.root ? "folder" : "chat")}<span>${esc(p.label)}</span>`, "button");
    b.title = p.root || "Không gắn với dự án nào";
    b.setAttribute("aria-pressed", String(state.only === p.root));
    b.onclick = () => { state.only = state.only === p.root ? null : p.root; if (state.only !== null) newChat(p.root ? p : null); drawChats(); };
    return b;
  }), Object.assign(el("row dim", `${icon("plus")}<span>Mở dự án khác</span>`, "button"), { onclick: openPicker }));

  const wanted = $("find").value.trim().toLowerCase();
  const rows = state.chats.filter((c) => (wanted ? `${c.title} ${c.label}`.toLowerCase().includes(wanted) : state.only === null || c.project === state.only));
  for (const t of state.turns.values()) {                       // just begun: not in the list of the hub yet
    if (!t.parked && t.text && !wanted && !state.chats.some((c) => c.id === t.chat) && !rows.some((c) => c.id === t.chat)) rows.unshift({ id: t.chat, title: short(t.text), label: "", project: "" });
  }
  const nodes = [];
  let group = "";
  for (const chat of rows) {
    const when = age(chat.last);
    if (when !== group) nodes.push(el("group", (group = when)));
    const working = [...state.turns.values()].some((t) => t.chat === chat.id && !t.parked);
    const now = working ? "Đang làm" : state.waiting.has(chat.id) ? "Chờ bạn trả lời" : state.unread.has(chat.id) ? "Có trả lời mới" : "";
    const about = [now && `<em${state.waiting.has(chat.id) && !working ? ' class="ask"' : ""}>${now}</em>`, esc(chat.label)].filter(Boolean).join(" · ");
    const row = el("row chat" + (chat.id === state.chat ? " on" : ""), `<button class="open"${chat.id === state.chat ? ' aria-current="true"' : ""} title="${esc(chat.title)}"><span>${esc(chat.title)}</span>${about ? `<small>${about}</small>` : ""}</button>` +
      (working ? '<i class="spin"></i>' : now ? `<i class="mark${state.waiting.has(chat.id) ? "" : " new"}"></i>` : "") +
      `<button class="icon del" title="Xoá cuộc trò chuyện" aria-label="Xoá cuộc trò chuyện ${esc(chat.title)}">${icon("trash")}</button>`);
    row.querySelector(".open").onclick = () => openChat(chat.id);
    row.querySelector(".del").onclick = () => askDelete(row, chat);
    nodes.push(row);
  }
  if (!rows.length) nodes.push(el("empty", wanted ? "Không có cuộc trò chuyện nào khớp." : "Chưa có cuộc trò chuyện nào."));
  $("chats").replaceChildren(...nodes);
  const now = state.chats.find((c) => c.id === state.chat);
  $("title").textContent = $("title").title = now?.title || "Cuộc trò chuyện mới";
  document.title = `${state.waiting.size ? "● Chờ bạn · " : ""}${now?.title ? `${now.title} · ` : ""}Agent Hub`;          // seen in the taskbar too
}

function askDelete(row, chat) {
  const box = el("sure", "<span>Xoá hẳn?</span>");
  const yes = el("danger", "Xoá", "button"), no = el("", "Giữ lại", "button");
  yes.onclick = async () => {
    try {
      await api("delete", { chat: chat.id });
      tell(`Đã xoá «${chat.title}».`);
      input.focus();
      state.waiting.delete(chat.id);
      if (chat.id === state.chat) newChat(state.project);
      loadChats();
    } catch (err) { box.replaceChildren(el("", esc(err.message), "span")); }
  };
  const keep = () => { drawChats(); input.focus(); };
  no.onclick = keep;
  box.onkeydown = (e) => { if (e.key === "Escape") { e.stopPropagation(); keep(); } };
  box.append(yes, no);
  row.replaceChildren(box);
  no.focus();
}

function setProject(project) {
  state.project = project || null;
  $("project-name").textContent = project ? project.label : "Chat chung";
  $("project").title = project ? `${project.root}\nBấm để đổi dự án` : "Chọn dự án để làm việc";
  $("project").classList.toggle("on", Boolean(project));
}

/** The address names the conversation: Back, Forward and a reload find it again. */
function place(id) {
  const wanted = id ? `#${id}` : "";
  if (location.hash !== wanted) history.pushState(null, "", wanted || location.pathname);
}
function openPlace() {
  const id = location.hash.slice(1);
  return /^web-[\w-]{4,60}$/.test(id) ? openChat(id) : newChat(null);
}
addEventListener("popstate", openPlace);

function leaveChat() {
  if (state.chat) state.drafts[state.chat] = input.value;
  for (const turn of state.turns.values()) turn.el = turn.draftEl = null;
}

function newChat(project = state.project) {
  leaveChat();
  state.chat = newId();
  state.fresh = true;
  place("");
  setProject(project && project.root ? { root: project.root, label: project.label } : null);
  input.value = "";
  welcome();
  drawLine();
  typed();
  drawChats();
  input.focus();
}

async function openChat(id, { project, keep } = {}) {
  leaveChat();
  state.chat = id;
  place(id);
  state.unread.delete(id);
  if (project !== undefined) setProject(project);
  stream.replaceChildren();
  let got;
  try {
    got = await api("open", { chat: id });
  } catch (err) { return void put(errorView(err.message, () => openChat(id))); }
  if (state.chat !== id) return;
  const later = [...stream.children];                       // events that came in the meantime
  state.fresh = !got.history.length && !got.question && !got.running && !later.length;
  setProject(got.project);
  stream.replaceChildren();
  got.history.forEach((m) => stream.append(m.role === "user" ? userView(m.content) : replyView({ agent: m.agent, text: m.content, files: m.files })));
  if (got.question) {
    if (got.asked) stream.append(userView(got.asked));
    stream.append(questionView(got.question));
    state.waiting.add(id);
  } else state.waiting.delete(id);
  const mine = [...state.turns.values()].filter((t) => t.chat === id && !t.parked);
  if (got.running && !mine.length) {
    const turn = { id: "?" + id, chat: id, text: got.running.label, files: [], el: null, started: Date.now() - got.running.seconds * 1000, steps: got.running.step ? [got.running.step] : [], unknown: true };
    state.turns.set(turn.id, turn);
    mine.push(turn);
  }
  mine.forEach((turn) => { if (!turn.quiet && turn.text) stream.append(userView(turn.text, turn.files)); stream.append(workView(turn)); showDraft(turn); });
  if (keep) stream.append(...later);
  if (!stream.children.length) welcome();
  input.value = state.drafts[id] || "";
  typed();
  drawLine();
  drawChats();
  if (got.question && stream.lastElementChild) toStart(stream.lastElementChild);
  else toEnd();
  input.focus();
}

// ------------------------------------------------------------------ the box to write in
function typed() {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 260)}px`;
  showBusy();
  suggest();
}

function hideSuggest() {
  $("suggest").hidden = true;
  input.removeAttribute("aria-activedescendant");
}

function suggest() {
  const word = /^\/(\S*)$/.exec(input.value.slice(0, input.selectionStart));
  const box = $("suggest");
  if (!word) return hideSuggest();
  const q = word[1].toLowerCase();
  const found = state.commands.filter((c) => (q ? c.name.startsWith(q) : !c.hidden)).concat(q.length > 1 ? state.commands.filter((c) => !c.name.startsWith(q) && c.description.toLowerCase().includes(q)) : []).slice(0, 14);
  box.found = found;
  state.picked = Math.min(state.picked, Math.max(0, found.length - 1));
  if (!found.length) return hideSuggest();
  box.hidden = false;
  input.setAttribute("aria-activedescendant", `s-${state.picked}`);
  box.replaceChildren(...found.map((c, i) => {
    const row = el("s-row" + (i === state.picked ? " on" : ""), `<b>/${esc(c.name)}</b><span>${esc(c.description)}</span>`);
    row.id = `s-${i}`;
    row.setAttribute("role", "option");
    row.setAttribute("aria-selected", String(i === state.picked));
    row.onmousedown = (e) => { e.preventDefault(); take(c); };
    return row;
  }));
  box.querySelector(".on")?.scrollIntoView({ block: "nearest" });
}

function take(command) {
  hideSuggest();
  if (command.name === "new") { input.value = ""; return newChat(); }
  if (command.name === "settings") { input.value = ""; typed(); return openSettings(); }
  if (command.name === "project") { input.value = ""; typed(); return openPicker(); }
  const rest = input.value.slice(input.selectionStart);
  input.value = `/${command.name} ${rest.trimStart()}`;
  input.setSelectionRange(command.name.length + 2, command.name.length + 2);
  typed();
  hideSuggest();
}

input.addEventListener("input", () => { state.picked = 0; typed(); });
input.addEventListener("blur", () => setTimeout(hideSuggest, 120));
input.addEventListener("keydown", (e) => {
  if (e.isComposing || e.keyCode === 229) return;                        // Enter and Tab belong to the Vietnamese keyboard until the word is done
  const box = $("suggest");
  if (!box.hidden && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
    e.preventDefault();
    state.picked = (state.picked + (e.key === "ArrowDown" ? 1 : box.found.length - 1)) % box.found.length;
    return suggest();
  }
  const whole = !box.hidden && input.value.trim() === `/${box.found[state.picked]?.name}`;
  if (!box.hidden && (e.key === "Tab" || (e.key === "Enter" && !whole))) { e.preventDefault(); return take(box.found[state.picked]); }
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); }
});
$("composer").addEventListener("submit", (e) => { e.preventDefault(); submit(); });
$("composer").addEventListener("mousedown", (e) => { if (e.target.id === "composer" || e.target.className === "bar") { e.preventDefault(); input.focus(); } });
$("stop").onclick = stop;

// ------------------------------------------------------------------ files
function drawChips() {
  $("chips").replaceChildren(...state.files.map((f) => {
    const chip = el("chip" + (f.path ? "" : " busy"), `${f.preview ? `<img src="${f.preview}" alt="">` : icon("file")}<span>${esc(f.name)}</span><button type="button" aria-label="Bỏ ${esc(f.name)}">${icon("close")}</button>`, "span");
    chip.querySelector("button").onclick = () => { state.files = state.files.filter((x) => x !== f); drawChips(); };
    return chip;
  }));
  showBusy();
}

async function attach(list) {
  for (const file of list) {
    const item = { name: file.name || "anh-dan.png", path: "", preview: file.type.startsWith("image/") ? URL.createObjectURL(file) : "" };
    state.files.push(item);
    drawChips();
    try {
      const sent = await fetch(`/upload?name=${encodeURIComponent(item.name)}`, { method: "POST", headers: { "X-Agent-Hub": "1" }, body: file });
      const got = await sent.json();
      if (got.error) throw new Error(got.error);
      item.path = got.path;
    } catch (err) {
      state.files = state.files.filter((x) => x !== item);
      put(errorView(`Không thêm được ${item.name}: ${err.message}`));
    }
    drawChips();
  }
  input.focus();
}
$("attach").onclick = () => $("files").click();
$("files").onchange = () => { attach([...$("files").files]); $("files").value = ""; };
input.addEventListener("paste", (e) => {
  const files = [...(e.clipboardData?.files || [])];
  if (files.length) { e.preventDefault(); attach(files); }
});
let over = 0;
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
addEventListener("dragenter", (e) => { if (hasFiles(e) && !$("settings").open) { over += 1; $("drop").hidden = false; } });
addEventListener("dragleave", (e) => { if (hasFiles(e) && --over <= 0) { over = 0; $("drop").hidden = true; } });
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("drop", (e) => { e.preventDefault(); if ($("settings").open) return; over = 0; $("drop").hidden = true; attach([...(e.dataTransfer?.files || [])]); });

// ------------------------------------------------------------------ choosing a project
let folder = null;
async function openPicker() {
  picker.showModal();
  $("p-find").value = "";
  await browse("");
  $("p-find").focus();
}

async function browse(path) {
  $("p-error").textContent = "";
  $("p-list").setAttribute("aria-busy", "true");
  try {
    folder = await api("folders", { path });
    $("p-find").value = "";
    drawPicker();
  } catch (err) { $("p-error").textContent = err.message; }
  $("p-list").removeAttribute("aria-busy");
}

function drawPicker() {
  const wanted = $("p-find").value.trim().toLowerCase();
  const fits = (name) => !wanted || name.toLowerCase().includes(wanted);
  const rows = [];
  $("p-where").textContent = folder.path || "Dự án đã biết. Chọn một ổ đĩa bên dưới để tìm thư mục khác.";
  const row = (name, note, pic, act) => {
    const end = note.length > 46 ? `…${note.slice(-45)}` : note;               // two folders differ at the end of their paths
    const b = el("row", `${icon(pic)}<span>${esc(name)}</span>${note ? `<small>${esc(end)}</small>` : ""}`, "button");
    b.title = note;
    b.onclick = act;
    return b;
  };
  if (folder.path) rows.push(row("Quay lại", "", "back", () => browse(folder.up || "")));
  else if (!wanted) rows.push(row("Chat chung", "không gắn với dự án nào", "chat", () => { picker.close(); state.only = null; newChat(null); }));
  folder.projects.filter((p) => fits(p.label + p.root)).forEach((p) => rows.push(row(p.label, p.root, "folder", () => choose(p.root))));
  if (!folder.path && folder.folders.length && !wanted) rows.push(el("group", "Tìm trong máy"));
  folder.folders.filter((f) => fits(f.name)).forEach((f) => rows.push(row(f.name, f.project ? "dự án" : "", "folder", () => (f.project ? choose(f.path) : browse(f.path)))));
  $("p-list").replaceChildren(...(rows.length ? rows : [el("empty", "Không có gì khớp.")]));
  $("p-choose").hidden = !folder.choose;
}

async function choose(path) {
  try {
    const got = await api("choose", { path });
    picker.close();
    state.only = null;
    newChat(got);
    if (got.note) put(noteView("Agent được đọc thư mục này, và chỉ sửa file khi bạn duyệt."), true);
    await loadChats();
  } catch (err) { $("p-error").textContent = err.message; }
}
$("project").onclick = openPicker;
$("p-close").onclick = () => picker.close();
$("p-choose").onclick = () => choose(folder.path);
$("p-find").oninput = () => { if (folder && !/^[a-z]:|^[\\/~]/i.test($("p-find").value)) drawPicker(); };
$("p-find").onkeydown = (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  const typedPath = $("p-find").value.trim().replace(/^"|"$/g, "");
  if (/^[a-z]:|^[\\/~]/i.test(typedPath)) browse(typedPath);
  else [...$("p-list").querySelectorAll("button.row")].find((b) => !/Quay lại/.test(b.textContent))?.click();
};
picker.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  const rows = [$("p-find"), ...$("p-list").querySelectorAll("button.row")], at = rows.indexOf(document.activeElement);
  if (at < 0) return;
  e.preventDefault();
  rows[Math.max(0, Math.min(rows.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)))].focus();
});
picker.addEventListener("click", (e) => { if (e.target === picker) picker.close(); });

// ------------------------------------------------------------------ clicks in messages, keys, looks
async function copy(button, text) {
  await navigator.clipboard.writeText(text);
  if (button.dataset.busy) return;
  const old = button.innerHTML;
  button.dataset.busy = "1";
  button.innerHTML = `${icon("check")}<span>Đã chép</span>`;
  tell("Đã chép.");
  setTimeout(() => { button.innerHTML = old; delete button.dataset.busy; }, 1400);
}
stream.addEventListener("click", (e) => {
  const act = e.target.closest("[data-act]");
  if (act?.dataset.act === "copy-code") return void copy(act, act.closest(".code").querySelector("code").textContent);
  if (act?.dataset.act === "copy") return void copy(act, act.closest(".msg").dataset.raw);
  if (act?.dataset.act === "again") { input.value = act.closest(".msg").dataset.raw; typed(); hideSuggest(); return input.focus(); }
  if (act?.dataset.act === "undo") { act.remove(); return say("/undo"); }
  if (act?.dataset.act === "zoom") { e.preventDefault(); return act.classList.toggle("large"); }
  const link = e.target.closest("a[href]");
  if (link && /^(https?|mailto):/.test(link.getAttribute("href"))) {
    e.preventDefault();
    api("visit", { url: link.href }).catch((err) => put(errorView(err.message)));
  }
});

const night = matchMedia("(prefers-color-scheme: dark)");
/** Follows the computer until the user picks one. */
function setTheme(theme = localStorage.theme || (night.matches ? "dark" : "light")) {
  document.documentElement.dataset.theme = theme;
  $("theme").innerHTML = icon(theme === "dark" ? "sun" : "moon");
}
$("theme").onclick = () => { localStorage.theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; setTheme(); };
night.onchange = () => setTheme();
const fold = () => {
  const folded = document.body.classList.toggle("folded");
  if (!narrow.matches) localStorage.fold = folded ? "1" : "";
};
$("chats").addEventListener("click", (e) => { if (narrow.matches && e.target.closest(".open")) document.body.classList.add("folded"); });
$("fold").onclick = () => { fold(); $("unfold").focus(); };
$("unfold").onclick = () => { fold(); $("fold").focus(); };
$("scrim").onclick = fold;
$("new").onclick = $("new-top").onclick = () => newChat();
$("find").oninput = drawChats;
$("open-settings").onclick = () => openSettings();
$("commands").onclick = () => { input.value = "/"; input.focus(); input.setSelectionRange(1, 1); typed(); };
addEventListener("keydown", (e) => {
  if ($("settings").open) return;
  if (e.key === "Escape" && !picker.open) { if (!$("suggest").hidden) hideSuggest(); else if (narrow.matches && !document.body.classList.contains("folded")) fold(); else if (busyHere()) stop(); }
  if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "o") { e.preventDefault(); newChat(); }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") { e.preventDefault(); fold(); }
  if ((e.ctrlKey || e.metaKey) && e.key === "," && !picker.open) { e.preventDefault(); openSettings(); }
});

document.querySelectorAll("[data-icon]").forEach((node) => { node.innerHTML = icon(node.dataset.icon); });
setTheme();
const narrow = matchMedia("(max-width: 719px)");
const foldAsFits = () => document.body.classList.toggle("folded", Boolean(localStorage.fold) || narrow.matches);
narrow.onchange = foldAsFits;
foldAsFits();
async function begun() {
  const kept = JSON.parse(sessionStorage.kept || "{}");                    // a reload loses neither what was typed nor what waits
  delete sessionStorage.kept;
  listen();
  loadChats();
  await openPlace();
  if (kept.text) { input.value = kept.text; typed(); }
  state.line = kept.line || [];
  drawLine();
  if (state.line.length && !state.turns.size) nextInLine();
}
begun();
api("commands").then((got) => { state.commands = got.commands; }).catch(() => {});
