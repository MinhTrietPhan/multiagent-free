/* Cài đặt: everything the hub lets the user set. Loaded after app.js and text.js; POST /api/settings.<method> (web/settings.py). */
"use strict";

const setBox = $("settings"), setBody = $("set-body");
const S = { data: null, at: "general", env: {}, code: {}, restart: false, left: false, login: 0, waits: false };

const SECTIONS = [
  ["general", "Chung", "gear"], ["model", "Model và khoá", "key"], ["connect", "Kết nối", "plug"], ["plugins", "Plugin", "puzzle"], ["skills", "Skill", "spark"], ["memory", "Trí nhớ", "keep"],
  ["code", "Viết code", "code"], ["workspace", "Dự án", "folder"], ["research", "Tra cứu và tài liệu", "globe"], ["daily", "Việc hằng ngày", "screen"],
  ["privacy", "Quyền riêng tư", "shield"], ["telegram", "Telegram", "send"], ["data", "Sao lưu và kiểm tra", "save"],
];
const ENV_IN = { model: ["model"], workspace: ["workspace"], research: ["research", "media"], daily: ["daily"], privacy: ["privacy"], telegram: ["telegram"] };
const ELSEWHERE = { HUB_STREAM: "general", HUB_BACKUP_DIR: "data" };          // these fields are shown in another section
const PLAIN = ["GOOGLE_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "HUB_THINKING", "HUB_MODELS"];          // the rest of Model is "Nâng cao"
const CODE_LABELS = {
  approval_mode: ["Chế độ duyệt", "Agent luôn hỏi bạn trước khi sửa file"],
  model_strategy: ["Cách chọn model", "", { cheap: "Luôn model thường", hybrid: "Model mạnh khi cần", strong: "Luôn model mạnh" }],
  max_repair_attempts: ["Số lần tự sửa lỗi", ""],
  max_rounds: ["Số vòng làm việc", "Sau mỗi bản sửa, agent có thể làm tiếp hoặc hỏi bạn"],
  explore_rounds: ["Số lượt đọc và tìm trước khi đề xuất", "0 = tắt"],
  max_tool_calls: ["Giới hạn thao tác mỗi lần chạy", ""],
  max_llm_calls: ["Giới hạn request mỗi việc", ""],
  max_context_chars: ["Lượng code gửi mỗi lần (ký tự)", ""],
  auto_run_tests: ["Tự chạy kiểm tra và chạy thử", "pytest, ruff, npm test, go test, cargo check…"],
  command_timeout: ["Thời gian tối đa mỗi lệnh (giây)", ""],
  python_path: ["Python của dự án", "Trống: .venv của dự án, không có thì Python của hub"],
  learn_skills: ["Ghi lại cách làm sau khi thành công", "Lưu vào .hub/skills của dự án"],
  repro_first: ["Tái hiện lỗi trước khi sửa", "Viết một đoạn chạy ra đúng lỗi rồi mới sửa"],
  web_research: ["Cho tra web khi đang sửa code", "Chỉ gửi câu hỏi chung, không gửi code"],
  auto_repair: ["Tự sửa tiếp sau khi bạn duyệt", "Chỉ trong các file đã duyệt, dừng khi lỗi lặp lại"],
  plan_branch: ["Kế hoạch dài làm trên nhánh riêng", "Duyệt một lần, các bước tự áp dụng trên nhánh hub/…"],
  plan_commits: ["Commit mỗi bước của kế hoạch", "Chỉ trên nhánh hub/…"],
  verify_draft: ["Thử bản sửa trước khi hỏi bạn", "Chạy kiểm tra trong một bản sao của dự án"],
  adaptive_budget: ["Thêm lượt khi đang tiến triển", "Lỗi giảm dần, hoặc qua được lỗi này tới lỗi khác, thì được sửa thêm tối đa 2 lần"],
  escalate_model: ["Đổi sang model mạnh khi bị kẹt", "Khi sửa mãi vẫn cùng một lỗi"],
  second_opinion: ["Model thứ hai đọc lại bản sửa lớn", "Tốn thêm 1 request"],
};

// ------------------------------------------------------------------ building blocks
/** An element. Text children are text: nothing from outside is read as HTML. */
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node[key] = value;
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
const pic = (name) => { const s = h("span", { class: "pic" }); s.innerHTML = icon(name); return s; };
const button = (text, onclick, cls = "") => h("button", { type: "button", class: cls, onclick }, text);
const note = (text) => h("p", { class: "set-note" }, text);
const tag = (text, kind = "") => h("span", { class: `tag ${kind}` }, text);
let rowId = 0;

function row(label, help, control, wide = false) {
  const id = `set-row-${++rowId}`;
  const field = control.matches?.("input, select, textarea, button") ? control : control.querySelector?.("input, select, textarea");
  if (field) { field.id = field.id || id; if (help) field.setAttribute("aria-describedby", `${id}-h`); }
  return h("div", { class: `set-row${wide ? " wide" : ""}` },
    h("div", { class: "set-label" }, field ? h("label", { for: field.id }, label) : h("span", {}, label), help ? h("small", { id: `${id}-h` }, help) : null), control);
}
function toggle(on, change, label) {
  const box = h("input", { type: "checkbox", role: "switch", class: "switch", "aria-label": label });
  box.checked = Boolean(on);
  box.onchange = () => change(box.checked, box);
  return box;
}
function choose1(options, value, change) {
  const list = h("select", { onchange: () => change(list.value) }, ...options.map(([v, text]) => h("option", { value: v }, text)));
  list.value = value;
  return list;
}
const group = (title, ...children) => h("section", { class: "set-group" }, title ? h("h3", {}, title) : null, ...children);
const card = (...children) => h("div", { class: "set-card" }, ...children);

/** Asks in place: the buttons of `where` become "Sure?" and come back when the user keeps it. */
function sure(where, text, yes, act) {
  const before = [...where.childNodes];
  const back = () => { where.replaceChildren(...before); before.find((b) => b.focus)?.focus(); };
  const keep = button("Giữ lại", back);
  where.replaceChildren(h("span", { class: "set-ask" }, text), button(yes, (e) => work(e.currentTarget, act).then((ok) => { if (!ok) back(); }), "danger"), keep);
  keep.focus();
}

let saidFor = 0;
/** One line at the bottom of the page (and for screen readers). */
function said(text, bad = false) {
  clearTimeout(saidFor);
  $("set-said").textContent = text;
  $("set-said").classList.toggle("bad", bad);
  if (text) saidFor = setTimeout(() => { $("set-said").textContent = ""; drawBar(); }, bad ? 12000 : 5000);
  drawBar();
}
/** Runs a request behind a button; true when it worked. */
async function work(node, act) {
  if (node) { node.disabled = true; node.classList.add("busy"); }
  try { await act(); return true; } catch (err) { said(err.message, true); return false; } finally { if (node) { node.disabled = false; node.classList.remove("busy"); } }
}
/** A request whose answer holds new parts of the page's data. */
async function put1(method, params = {}) {
  const got = await api(`settings.${method}`, params);
  for (const key of ["env", "overview", "code", "mcp", "telegram", "plugins", "skills", "memory", "backup", "models"]) if (got[key] !== undefined) S.data[key] = got[key];
  return got;
}
const pending = () => Object.keys(S.env).length + Object.keys(S.code).length;

function drawBar() {
  const n = pending(), text = $("set-said").textContent;
  const acts = n ? [button("Bỏ thay đổi", () => { S.env = {}; S.code = {}; said("Đã bỏ các thay đổi."); draw(); }), button("Lưu", (e) => work(e.currentTarget, saveAll), "primary")]
    : S.restart ? [button("Khởi động lại", (e) => work(e.currentTarget, restart), "primary")] : [];
  $("set-acts").replaceChildren(...acts);
  if (!text && n) $("set-said").textContent = `${n} thay đổi chưa lưu`;
  else if (!text && S.restart) $("set-said").textContent = "Khởi động lại để mọi thay đổi có tác dụng";
  $("set-bar").hidden = !n && !S.restart && !text;
}
function changed(where, key, value, was) {
  if (String(value) === String(was)) delete S[where][key]; else S[where][key] = value;
  clearTimeout(saidFor);
  $("set-said").textContent = "";
  $("set-said").classList.remove("bad");
  drawBar();
}
async function saveAll() {
  if (Object.keys(S.env).length) { await put1("saveEnv", { values: S.env }); S.env = {}; S.restart = true; }
  if (Object.keys(S.code).length) { await put1("saveCode", { values: S.code }); S.code = {}; }
  said(S.restart ? "Đã lưu. Khởi động lại để mọi thay đổi có tác dụng." : "Đã lưu.");
  draw();
}
/** The server starts again with the new settings; this window waits for it. */
async function restart() {
  await api("restart");
  said("Đang khởi động lại…");
  sessionStorage.settings = S.at;
  const end = Date.now() + 45000;
  await new Promise((r) => setTimeout(r, 1500));
  while (Date.now() < end) {
    try { await api("commands"); return location.reload(); } catch { await new Promise((r) => setTimeout(r, 500)); }
  }
  delete sessionStorage.settings;
  throw new Error("Chưa khởi động lại được. Đóng cửa sổ này rồi mở lại Agent Hub.bat.");
}

// ------------------------------------------------------------------ fields of .env
function fieldRow(f) {
  const now = S.env[f.key] ?? f.value, set = (v) => changed("env", f.key, v, f.value);
  if (f.type === "bool") {
    const yes = (v) => (v === "" || v === undefined ? f.default : ["true", "1", "yes", "on"].includes(String(v).toLowerCase()));
    return row(f.label, f.help, toggle(yes(now), (on) => changed("env", f.key, String(on), String(yes(f.value)))));
  }
  if (f.type.startsWith("select:")) return row(f.label, f.help, choose1([["", "Mặc định"], ...f.type.slice(7).split("|").map((o) => [o, o])], now, set));
  if (f.type === "secret") return keyRow(f);
  const box = h("input", { type: f.type === "int" ? "number" : "text", value: now, placeholder: f.type === "int" ? "Mặc định" : "Để trống", autocomplete: "off", spellcheck: "false", list: f.type === "model" ? "set-models" : null });
  box.oninput = () => set(box.value);
  const help = [f.help, f.effective && f.effective !== f.value ? `Đang dùng: ${f.effective}` : ""].filter(Boolean).join(". ");
  return row(f.label, help, box, f.type !== "int");
}
function keyRow(f) {
  const box = h("input", { type: "password", value: S.env[f.key] || "", placeholder: f.set ? `Đã có (${f.hint}), dán khoá mới để thay` : "Chưa có, dán khoá vào đây", autocomplete: "off", spellcheck: "false" });
  const result = h("span", { class: "set-result", role: "status" });
  box.oninput = () => { if (test && !test.isConnected) box.after(test); result.textContent = ""; changed("env", f.key, box.value.trim(), ""); };
  const test = S.data.key_tests.includes(f.key) && button("Thử khoá", () => work(test, async () => {
    const got = await api("settings.testKey", { name: f.key, value: box.value });
    result.textContent = got.text;
    result.className = `set-result ${got.ok ? "good" : "bad"}`;
  }));
  const drop = f.set && f.in_file && button("Xoá", () => sure(acts, "Xoá khoá này?", "Xoá", async () => { await put1("saveEnv", { values: { [f.key]: null } }); delete S.env[f.key]; S.restart = true; said("Đã xoá khoá."); draw(); }), "quiet");
  const acts = h("span", { class: "acts" }, drop);
  const get = !f.set && S.data.key_pages[f.key] && button("Lấy khoá", () => work(get, () => api("visit", { url: S.data.key_pages[f.key] })));
  return row(f.label, f.help, h("div", { class: "set-with" }, box, get, f.set || S.env[f.key] ? test : null, drop ? acts : null, result), true);
}
const fieldsOf = (id) => S.data.env.filter((f) => (ELSEWHERE[f.key] ? ELSEWHERE[f.key] === id : (ENV_IN[id] || []).includes(f.section)));
const envRows = (id, keep = () => true) => fieldsOf(id).filter(keep).map(fieldRow);
const modelNames = () => h("datalist", { id: "set-models" }, ...S.data.models.names.map((m) => h("option", { value: m })));

function codeRow(f) {
  const [label, help, names] = CODE_LABELS[f.key] || [f.key, ""], now = S.code[f.key] ?? f.value, set = (v) => changed("code", f.key, v, f.value);
  if (f.type === "bool") return row(label, help, toggle(now, set));
  if (f.type === "select") return row(label, help, choose1(f.options.map((o) => [o, names?.[o] || o]), now, set));
  if (f.type === "readonly") return row(label, help, h("span", { class: "dim" }, f.value === "approve" ? "Luôn hỏi" : f.value));
  const box = h("input", { type: f.type === "int" ? "number" : "text", min: f.min, max: f.max, value: now, autocomplete: "off", spellcheck: "false" });
  box.oninput = () => set(box.value);
  return row(label, [help, f.type === "int" ? `Từ ${f.min} đến ${f.max}` : ""].filter(Boolean).join(". "), box, f.type !== "int");
}

// ------------------------------------------------------------------ sections
const PAGES = {
  general() {
    const o = S.data.overview, theme = localStorage.theme || "";
    const looks = h("div", { class: "segments", role: "radiogroup", "aria-label": "Màu nền" }, ...[["", "Theo máy"], ["light", "Sáng"], ["dark", "Tối"]].map(([value, text]) => {
      const pick = h("input", { type: "radio", name: "set-theme", value });
      pick.checked = theme === value;
      pick.onchange = () => { if (value) localStorage.theme = value; else delete localStorage.theme; setTheme(); };
      return h("label", {}, pick, h("span", {}, text));
    }));
    return [
      group("Giao diện", h("div", { class: "set-row" }, h("div", { class: "set-label" }, h("span", {}, "Màu nền")), looks), envRows("general")),
      group("Bản đang chạy",
        row("Phiên bản", "", h("span", { class: "dim" }, `${o.version} · Python ${o.python_version}`)),
        row("Dữ liệu của hub", o.data_dir, h("span")), row("File cài đặt", o.env_file, h("span")),
        row("Khởi động lại Agent Hub", "Dùng code và cài đặt mới nhất, cuộc trò chuyện vẫn còn", button("Khởi động lại", (e) => work(e.currentTarget, restart)))),
    ];
  },

  model() {
    const m = S.data.models, others = Object.entries(m.agents);
    const pick = choose1([["", "Tự chọn model tốt nhất còn lượt"], ...m.names.map((n) => [n, n])], m.chosen, (v) => work(pick, async () => { await put1("model", { model: v }); said(v ? `Mọi agent dùng ${v} trước.` : "Đã về tự chọn."); draw(); }));
    return [
      group("", row("Model dùng trước", "Có tác dụng ngay. Hết lượt thì tự chuyển sang model kế tiếp", pick),
        others.length ? note(`Chọn riêng bằng /model: ${others.map(([a, n]) => `${a} dùng ${n}`).join(", ")}.`) : null),
      group("Khoá", envRows("model", (f) => PLAIN.includes(f.key) && f.type === "secret")),
      group("Cách trả lời", envRows("model", (f) => PLAIN.includes(f.key) && f.type !== "secret")),
      h("details", { class: "set-more" }, h("summary", {}, "Nâng cao"), group("", envRows("model", (f) => !PLAIN.includes(f.key)))),
      modelNames(),
    ];
  },

  connect: () => connectPage(),
  plugins: () => pluginPage(),
  skills: () => skillPage(),

  memory() {
    const list = S.data.memory, box = h("input", { type: "text", maxlength: 400, placeholder: "vd: tôi thích câu trả lời ngắn", autocomplete: "off", "aria-label": "Điều cần nhớ" });
    const add = h("form", { class: "set-line" }, box, h("button", { class: "primary" }, "Nhớ"));
    add.onsubmit = (e) => { e.preventDefault(); if (box.value.trim()) work(e.submitter, async () => { await put1("memory", { add: box.value }); said("Đã nhớ."); draw(); setBody.querySelector(".set-line input").focus(); }); };
    return [
      note("Những điều agent nhớ về bạn ở mọi cuộc trò chuyện. Trong lúc chat, nhắn «nhớ là …» cũng được."),
      add,
      list.length ? h("ul", { class: "set-items" }, ...list.map((line) => {
        const acts = h("span", { class: "acts" });
        acts.append(button("Quên", () => sure(acts, "Quên dòng này?", "Quên", async () => { await put1("memory", { forget: line }); said("Đã quên."); draw(); }), "quiet"));
        return h("li", {}, h("span", { class: "grow" }, line), acts);
      })) : empty("Chưa nhớ điều gì."),
    ];
  },

  code() {
    const c = S.data.code, few = ["approval_mode", "model_strategy", "auto_run_tests", "verify_draft", "auto_repair", "web_research"];
    return [
      ...(c.warnings || []).map((w) => h("p", { class: "set-warn" }, w)),
      group("", c.fields.filter((f) => few.includes(f.key)).map(codeRow)),
      h("details", { class: "set-more" }, h("summary", {}, "Nâng cao"), group("", c.fields.filter((f) => !few.includes(f.key)).map(codeRow))),
    ];
  },

  workspace() {
    const kept = S.data.overview.created_projects;
    return [
      group("Thư mục agent được làm việc", note("Agent chỉ đọc và sửa trong những thư mục bạn đã cho phép. Bỏ một thư mục thì file trong đó vẫn còn nguyên."),
        kept.length ? h("ul", { class: "set-items" }, ...kept.map((path) => {
          const acts = h("span", { class: "acts" });
          acts.append(button("Bỏ", () => sure(acts, "Không cho agent vào nữa?", "Bỏ", async () => { await put1("forgetProject", { path }); said("Đã bỏ thư mục."); draw(); loadChats(); }), "quiet"));
          return h("li", {}, h("code", { class: "grow" }, path), acts);
        })) : empty("Chưa có thư mục nào."),
        button("Thêm dự án", () => { if (shut()) openPicker(); })),
      group("Khác", envRows("workspace")),
    ];
  },
  research: () => [group("Tra cứu", envRows("research", (f) => f.section === "research")), group("Ảnh và tài liệu", envRows("research", (f) => f.section === "media"))],
  daily: () => [group("", envRows("daily"))],
  privacy: () => [note("Trước khi gửi cho model, hub che khoá, mật khẩu và thông tin riêng ngay trên máy này."), group("", envRows("privacy")), group("Đã gửi gì đi", report("privacy", "Xem nhật ký"))],

  telegram() {
    const t = S.data.telegram, act = (action, more = {}) => async () => { const got = await put1("telegram", { action, ...more }); said(got.message || ""); draw(); };
    const log = h("pre", { class: "set-log", hidden: true, tabindex: "0" });
    return [
      group("Bot", row(t.running ? `Đang chạy${t.username ? ` · @${t.username}` : ""}` : "Đang tắt", t.error || "Chạy ngầm trên máy này để bạn nhắn từ điện thoại", h("span", { class: "acts" },
        t.running ? button("Khởi động lại", (e) => work(e.currentTarget, act("restart"))) : button("Bật bot", (e) => work(e.currentTarget, act("start")), "primary"),
        t.running && button("Tắt", (e) => work(e.currentTarget, act("stop"))))),
        t.supported ? row("Tự bật khi mở máy", "", toggle(t.autostart, (on, box) => work(box, act("autostart", { on })))) : null,
        row("Mã PIN", S.data.pin.replace(/[🔒🔐]\s*|`/gu, ""), h("span"))),
      group("Tài khoản", envRows("telegram"), note("Đổi mục này xong thì khởi động lại bot.")),
      group("Nhật ký", button("Xem nhật ký", (e) => work(e.currentTarget, async () => { log.textContent = (await put1("telegram", { action: "log" })).text || "Chưa có gì."; log.hidden = false; log.scrollTop = log.scrollHeight; })), log),
    ];
  },

  data() {
    const b = S.data.backup;
    return [
      group("Sao lưu", note("Trí nhớ, lịch nhắc, skill và lịch sử trò chuyện. Khoá không nằm trong bản sao lưu. Mỗi tuần hub tự tạo một bản."),
        row("Bản sao lưu", b.folder ? `Trong ${b.folder}` : "Đang tắt", button("Sao lưu ngay", (e) => work(e.currentTarget, async () => { await put1("backup"); said("Đã sao lưu."); draw(); }))),
        b.copies.length ? h("ul", { class: "set-items plain" }, ...b.copies.map((c) => h("li", {}, c))) : null, envRows("data")),
      group("Kiểm tra", report("doctor", "Kiểm tra máy và cài đặt"), report("usage", "Lượng đã dùng")),
      group("Gói tuỳ chọn", h("div", { class: "tags" }, ...Object.entries(S.data.overview.packages).map(([name, ok]) => tag(ok ? name : `${name}: chưa cài`, ok ? "good" : "")))),
    ];
  },
};
const empty = (text) => h("p", { class: "set-empty" }, text);

function report(name, label) {
  const out = h("div", { class: "body set-report", hidden: true });
  return h("div", {}, button(label, (e) => work(e.currentTarget, async () => { out.innerHTML = render((await api("settings.report", { name })).text); out.hidden = false; })), out);
}

// ------------------------------------------------------------------ connections
const lines = (text) => Object.fromEntries(text.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => { const at = l.search(/[=:]/); return at < 1 ? [l, ""] : [l.slice(0, at).trim(), l.slice(at + 1).trim()]; }));
const letter = (name) => h("span", { class: "letter", "aria-hidden": "true" }, name.replace(/[^\p{L}\p{N}]/gu, "").slice(0, 1).toUpperCase());
const TESTED = (test) => (test.ok ? `Kết nối được, có ${test.tools.length} công cụ.` : test.error);

function connectPage() {
  const mcp = S.data.mcp, servers = Object.entries(mcp.servers), free = mcp.connectors.filter((c) => !c.server);
  const named = (name) => mcp.connectors.find((c) => c.server === name);
  return [
    mcp.warning ? h("p", { class: "set-warn" }, mcp.warning) : null,
    note("Cho agent dùng dữ liệu và công cụ của dịch vụ khác, ngay trong lúc chat. Mỗi lần dùng, agent hỏi bạn trước."),
    group("Đang có", servers.length ? servers.map(([name, s]) => serverCard(name, s, named(name))) : empty("Chưa kết nối dịch vụ nào.")),
    free.length ? group("Thêm kết nối", h("div", { class: "set-grid" }, ...free.map(connectorCard))) : null,
    group("Kết nối khác", note("Gmail, Google Drive, Slack… chưa có ở trên vì họ chỉ cho ứng dụng đã được duyệt trước đăng nhập. Dịch vụ nào có MCP server và token thì thêm được ở đây."),
      h("div", { class: "acts" }, button("Tự thêm", (e) => e.currentTarget.parentNode.replaceWith(serverForm())),
        ...mcp.imports.map((from) => button(`Lấy từ ${from}`, (e) => work(e.currentTarget, async () => { const got = await put1("mcpImport", { source: from }); said((got.added.length ? `Đã thêm ${got.added.join(", ")}, đang tắt.` : "Không có kết nối mới.") + (got.skipped.length ? ` Không dùng được: ${got.skipped.join(", ")}.` : "")); draw(); }))))),
  ];
}

function serverCard(name, s, known) {
  const locked = s.source === "env", tools = s.tools, acts = h("div", { class: "acts" });
  const status = s.paused ? tag("Plugin đang tắt") : !s.enabled ? tag("Đang tắt") : s.auth === "oauth" && !s.signed_in ? tag("Cần đăng nhập", "bad") : tools ? tag(`${tools.length} công cụ`, "good") : tag("Chưa kiểm tra");
  const flip = !locked && toggle(s.enabled, (on, box) => work(box, async () => { await put1("mcpPatch", { name, enabled: on }); said(on ? "Đã bật." : "Đã tắt."); draw(name); }), `Bật ${known?.name || name}`);
  acts.append(...[
    button("Kiểm tra", (e) => work(e.currentTarget, async () => { const got = await put1("mcpTest", { name }); draw(name); said(TESTED(got.test), !got.test.ok); })),
    s.url && !locked && (s.auth === "oauth" || !Object.keys(s.headers || {}).length) && button(s.auth === "oauth" ? "Đăng nhập lại" : "Đăng nhập", (e) => signIn(e.currentTarget.closest(".set-card"), { name })),
    !locked && button("Sửa", () => box.replaceChildren(serverForm(name, s))),
    !locked && button("Xoá", () => sure(acts, `Xoá kết nối ${known?.name || name}?`, "Xoá", async () => { await put1("mcpDelete", { name }); said("Đã xoá kết nối."); draw(); })),
  ].filter(Boolean));
  const allowed = (s.allowed_tools || []).map((t) => h("span", { class: "tag" }, t, h("button", { type: "button", class: "drop", title: "Hỏi lại trước khi dùng", "aria-label": `Hỏi lại trước khi dùng ${t}`,
    onclick: (e) => work(e.currentTarget, async () => { await put1("mcpPatch", { name, allowed_tools: s.allowed_tools.filter((x) => x !== t) }); draw(name); }) }, pic("close"))));
  const box = card(
    h("div", { class: "card-top" }, letter(known?.name || name), h("div", { class: "grow" }, h("b", {}, known?.name || name), h("small", {}, s.description || known?.about || "")), status, flip),
    h("details", { "data-name": name }, h("summary", {}, "Chi tiết"),
      h("p", { class: "runs" }, s.url || [s.command, ...(s.args || [])].join(" ")),
      known ? note(`Thử hỏi: «${known.example}»`) : null, s.plugin ? note(`Đến từ plugin ${s.plugin}.`) : null, locked ? note("Khai trong HUB_MCP_SERVERS nên chỉ sửa được ở file cài đặt.") : null,
      tools?.length ? h("div", { class: "tags" }, ...tools.map((t) => tag(t))) : null,
      allowed.length ? h("div", { class: "tags" }, h("small", {}, "Được dùng không cần hỏi:"), ...allowed) : null, acts));
  return box;
}

function connectorCard(c) {
  const box = card();
  const start = () => {
    if (c.auth === "login") return signIn(box, { id: c.id }, c.name);
    if (c.auth === "open") return connect(null);
    const key = h("input", { type: "password", autocomplete: "off", spellcheck: "false", "aria-label": `Token của ${c.name}`, placeholder: "Dán token" });
    const form = h("form", { class: "set-form" }, h("p", { class: "set-note" }, c.key_help), h("div", { class: "set-line" }, key, h("button", { class: "primary" }, "Kết nối"), button("Thôi", () => box.replaceWith(connectorCard(c)))));
    form.onsubmit = (e) => { e.preventDefault(); connect(e.submitter, key.value); };
    box.classList.add("full");
    box.replaceChildren(h("b", {}, c.name), form);
    key.focus();
  };
  const go = button("Kết nối", start);
  const connect = (node, key = "") => work(node || go, async () => { const got = await put1("connect", { id: c.id, key }); if (!got.test.ok) throw new Error(got.test.error); draw(got.test.name); said(`Đã kết nối ${c.name}. ${TESTED(got.test)}`); });
  go.setAttribute("aria-label", `Kết nối ${c.name}`);
  box.append(h("div", { class: "card-top" }, letter(c.name), h("div", { class: "grow" }, h("b", {}, c.name), h("small", {}, c.about)), go));
  return box;
}

/** The sign-in page opens in the user's own browser; this window waits for it. */
async function signIn(box, what, label = "") {
  const mine = ++S.login, before = [...box.childNodes];
  const back = () => { box.classList.remove("full"); box.replaceChildren(...before); before.find((b) => b.focus)?.focus(); };
  const stop = button("Thôi", () => { S.login++; S.waits = false; back(); said("Đã huỷ đăng nhập."); api("settings.connectStop").catch(() => {}); });
  box.classList.add("full");
  box.replaceChildren(h("div", { class: "card-top" }, h("span", { class: "spin" }), h("div", { class: "grow", role: "status" }, h("b", {}, "Đang chờ bạn đăng nhập trên trình duyệt"), h("small", {}, "Một thẻ mới đã mở. Đăng nhập và bấm cho phép ở đó, rồi quay lại đây.")), stop));
  stop.focus();
  let test;
  S.waits = true;
  try { test = (await put1("connect", what)).test; } catch (err) { test = { ok: false, error: err.message }; }
  if (mine !== S.login) return;
  S.waits = false;
  if (test.ok) { draw(test.name || what.name); said(`Đã kết nối ${label || what.name}. ${TESTED(test)}`); } else { back(); said(test.error, true); }
}

function serverForm(name = "", s = {}) {
  const web = name ? Boolean(s.url) : true, show = (pairs) => Object.entries(pairs || {}).map(([k, v]) => `${k}=${v}`).join("\n");
  const f = {
    name: h("input", { type: "text", value: name, placeholder: "vd: ghi-chu", autocomplete: "off", spellcheck: "false" }),
    url: h("input", { type: "text", value: s.url || "", placeholder: "https://…/mcp", autocomplete: "off", spellcheck: "false" }),
    command: h("input", { type: "text", value: s.command ? [s.command, ...(s.args || [])].map((a) => (/\s/.test(a) ? `"${a}"` : a)).join(" ") : "", placeholder: "npx -y tên-gói", autocomplete: "off", spellcheck: "false" }),
    pairs: h("textarea", { rows: 2, placeholder: "TÊN=giá trị, mỗi dòng một mục", spellcheck: "false" }, show(s.url ? s.headers : s.env)),
  };
  const kind = choose1([["web", "Địa chỉ web"], ["local", "Chương trình trên máy"]], web ? "web" : "local", () => fit());
  const rows = { url: row("Địa chỉ", "", f.url, true), command: row("Lệnh chạy", "Chạy trên máy với quyền của bạn, chỉ thêm khi bạn tin nguồn của nó", f.command, true), pairs: row("Khoá", "", f.pairs, true) };
  const fit = () => { rows.url.hidden = kind.value !== "web"; rows.command.hidden = kind.value === "web"; rows.pairs.querySelector("label").textContent = kind.value === "web" ? "Header (nếu cần)" : "Biến môi trường (nếu cần)"; };
  const form = h("form", { class: "set-form set-card" }, h("b", {}, name ? `Sửa ${name}` : "Thêm kết nối"), row("Tên", "Chữ không dấu, số, gạch ngang", f.name, true), row("Loại", "", kind), rows.url, rows.command, rows.pairs,
    h("div", { class: "acts" }, h("button", { class: "primary" }, "Lưu và kiểm tra"), button("Thôi", () => draw(name))));
  form.onsubmit = (e) => {
    e.preventDefault();
    const words = [...f.command.value.matchAll(/"([^"]*)"|(\S+)/g)].map((m) => m[1] ?? m[2]), more = { enabled: name ? s.enabled : true, description: s.description || "" };
    const entry = kind.value === "web" ? { url: f.url.value.trim(), headers: lines(f.pairs.value), ...more } : { command: words[0] || "", args: words.slice(1), env: lines(f.pairs.value), ...more };
    work(e.submitter, async () => {
      const saved = f.name.value.trim();
      await put1("mcpSave", { name: saved, old_name: name, entry });
      const got = await put1("mcpTest", { name: saved });
      draw(saved);
      said(got.test.ok ? TESTED(got.test) : `Đã lưu, nhưng chưa kết nối được: ${got.test.error}`, !got.test.ok);
    });
  };
  fit();
  setTimeout(() => f[name ? "pairs" : "name"].focus());
  return form;
}

// ------------------------------------------------------------------ plugins
const SOURCES = [["anthropics/claude-plugins-official", "Plugin của Anthropic và đối tác"], ["anthropics/skills", "Bộ skill của Anthropic"]];

function pluginPage() {
  const seen = h("div", { class: "set-seen" }), box = h("input", { type: "text", placeholder: "github.com/chủ/repo hoặc đường dẫn thư mục", autocomplete: "off", spellcheck: "false", "aria-label": "Nguồn của plugin" });
  const find = h("form", { class: "set-line" }, box, h("button", { class: "primary" }, "Xem trước"));
  const look = async (node, params) => {
    const before = [...seen.childNodes], back = () => seen.replaceChildren(...before);
    seen.replaceChildren(card(h("div", { class: "card-top" }, h("span", { class: "spin" }), h("span", { role: "status" }, "Đang xem bên trong…"))));
    if (!await work(node, async () => { const got = await put1("plugin", params); seen.replaceChildren(got.plugin ? pluginPreview(got.plugin, params.action === "inside" ? back : () => seen.replaceChildren()) : pluginList(got, look)); seen.scrollIntoView({ block: "nearest" }); })) back();
  };
  find.onsubmit = (e) => { e.preventDefault(); look(e.submitter, { action: "look", source: box.value }); };
  return [
    note("Một plugin gói sẵn skill và kết nối. Dùng được plugin của Claude Code; phần lệnh, hook và agent phụ của nó thì hub bỏ qua."),
    group("Thêm plugin", find, h("div", { class: "acts" }, ...SOURCES.map(([source, text]) => button(text, (e) => { box.value = source; look(e.currentTarget, { action: "look", source }); }))), seen),
    group("Đã cài", S.data.plugins.length ? S.data.plugins.map((p) => pluginCard(p, look)) : empty("Chưa cài plugin nào.")),
  ];
}
function inside(p) {
  return [
    p.skills.length ? h("div", {}, h("small", {}, `${p.skills.length} skill`), h("ul", { class: "set-items plain" }, ...p.skills.map((s) => h("li", {}, h("b", {}, s.name), h("small", {}, s.description))))) : null,
    p.servers.length ? h("div", {}, h("small", {}, `${p.servers.length} kết nối, tắt sẵn cho tới khi bạn bật`), h("ul", { class: "set-items plain" }, ...p.servers.map((s) => h("li", {}, h("b", {}, s.name), h("small", { class: "runs" }, `${s.local ? "Chạy trên máy: " : ""}${s.runs}`))))) : null,
    p.unused.length ? note(`Không dùng tới: ${p.unused.join(", ")}.`) : null,
  ];
}
function pluginPreview(p, back) {
  return card(
    h("div", { class: "card-top" }, letter(p.name), h("div", { class: "grow" }, h("b", {}, p.name), h("small", {}, [p.version, p.author].filter(Boolean).join(" · ")))),
    p.description ? h("p", {}, p.description) : null, ...inside(p),
    note("Skill là lời hướng dẫn mà agent sẽ làm theo. Chỉ cài khi bạn tin nguồn này."),
    h("div", { class: "acts" }, button(p.installed ? "Cập nhật" : "Cài plugin", (e) => work(e.currentTarget, async () => { const got = await put1("plugin", { action: "install", token: p.token }); draw(got.installed); said(`Đã cài ${got.installed}.`); }), "primary"), button("Thôi", back)));
}
function pluginList(got, look) {
  const list = h("div", { class: "set-choices" }), box = h("input", { type: "search", placeholder: `Tìm trong ${got.choices.length} plugin`, "aria-label": "Tìm plugin" });
  const fill = () => {
    const q = box.value.trim().toLowerCase(), found = got.choices.filter((c) => !q || `${c.name} ${c.description}`.toLowerCase().includes(q));
    list.replaceChildren(...found.slice(0, 60).map((c) => h("div", { class: "set-choice" }, h("div", { class: "grow" }, h("b", {}, c.name), h("small", {}, c.description)),
      h("button", { type: "button", "aria-label": `Xem ${c.name}`, onclick: (e) => look(e.currentTarget, c.inside ? { action: "inside", token: got.token, inside: c.inside } : { action: "look", source: c.link }) }, "Xem"))),
      found.length > 60 ? note(`Còn ${found.length - 60} plugin nữa, gõ tên để tìm.`) : "", found.length ? "" : empty("Không có gì khớp."));
  };
  box.oninput = fill;
  fill();
  return card(box, list);
}
function pluginCard(p, look) {
  const acts = h("div", { class: "acts" });
  acts.append(p.source ? button("Tìm bản mới", (e) => look(e.currentTarget, { action: "look", source: p.source })) : "",
    button("Gỡ", () => sure(acts, `Gỡ ${p.name} cùng skill và kết nối của nó?`, "Gỡ", async () => { await put1("plugin", { action: "remove", name: p.name }); said(`Đã gỡ ${p.name}.`); draw(); })));
  return card(h("div", { class: "card-top" }, letter(p.name), h("div", { class: "grow" }, h("b", {}, p.name), h("small", {}, p.description || `${p.skills.length} skill, ${p.servers.length} kết nối`)),
    toggle(p.on, (on, box) => work(box, async () => { await put1("plugin", { action: "switch", name: p.name, on }); said(on ? "Đã bật." : "Đã tắt."); draw(p.name); }), `Bật ${p.name}`)),
    h("details", { "data-name": p.name }, h("summary", {}, "Chi tiết"), ...inside(p), p.source ? h("p", { class: "runs" }, p.source) : null, acts));
}

// ------------------------------------------------------------------ skills
function skillPage() {
  const mine = S.data.skills.filter((s) => s.own), rest = S.data.skills.filter((s) => !s.own);
  const place = h("div", { class: "set-first" }, button("Viết skill mới", () => place.replaceChildren(skillForm()), "primary"));
  return [
    note("Skill là cách làm một việc theo ý bạn, viết một lần rồi dùng lại: /skill <tên> <yêu cầu>."), place,
    group("Của bạn", mine.length ? mine.map(skillCard) : empty("Chưa có. Đang chat mà ưng ý thì nhắn /skill lưu <tên> để giữ lại cách làm.")),
    rest.length ? group("Có sẵn và từ plugin", rest.map(skillCard)) : null,
  ];
}
function skillCard(s) {
  const text = h("div", { class: "body" }), acts = h("div", { class: "acts" });
  const more = h("details", { "data-name": s.name }, h("summary", {}, "Xem"), text, acts);
  acts.append(button("Dùng", () => { if (!shut()) return; input.value = `/skill ${s.name} `; typed(); hideSuggest(); input.focus(); }),
    ...(s.own ? [button("Sửa", (e) => work(e.currentTarget, async () => { const got = await api("settings.skillShow", { name: s.name }); box.replaceChildren(skillForm(got)); })),
      button("Xoá", () => sure(acts, `Xoá skill ${s.name}?`, "Xoá", async () => { await put1("skillDelete", { name: s.name }); said("Đã xoá skill."); draw(); }))] : []));
  more.ontoggle = async () => { if (more.open && !text.childNodes.length) try { text.innerHTML = render((await api("settings.skillShow", { name: s.name })).body); } catch (err) { said(err.message, true); } };
  const box = card(h("div", { class: "card-top" }, h("div", { class: "grow" }, h("b", {}, s.name), h("small", {}, s.description)), s.plugin ? tag(s.plugin) : null, s.steps ? tag("tự chạy theo bước") : null,
    toggle(s.on, (on, node) => work(node, async () => { await put1("skillSwitch", { name: s.name, on }); said(on ? "Đã bật." : "Đã tắt."); }), `Bật ${s.name}`)), more);
  return box;
}
function skillForm(old = { name: "", description: "", body: "" }) {
  const f = { name: h("input", { type: "text", value: old.name, maxlength: 40, placeholder: "vd: tom-tat-hop", autocomplete: "off" }), description: h("input", { type: "text", value: old.description, maxlength: 200, placeholder: "vd: tóm tắt biên bản họp", autocomplete: "off" }),
    body: h("textarea", { rows: 8, placeholder: "1. Đọc hết biên bản\n2. Ghi quyết định, người làm, hạn\n3. Trả lời dưới 10 dòng" }, old.body) };
  const form = h("form", { class: "set-form set-card" }, h("b", {}, old.name ? `Sửa ${old.name}` : "Skill mới"), row("Tên", "", f.name, true), row("Dùng khi nào", "", f.description, true), row("Cách làm", "", f.body, true),
    h("div", { class: "acts" }, h("button", { class: "primary" }, "Lưu skill"), button("Thôi", () => draw())));
  form.onsubmit = (e) => { e.preventDefault(); work(e.submitter, async () => { await put1("skillSave", { name: f.name.value, description: f.description.value, body: f.body.value, old_name: old.name }); said("Đã lưu skill."); draw(); }); };
  setTimeout(() => f[old.name ? "body" : "name"].focus());
  return form;
}

// ------------------------------------------------------------------ the page
/** Draws the section again; `open`: the card whose details stay open. */
function draw(open = "") {
  const q = $("set-find").value.trim(), top = setBody.scrollTop;
  const focused = document.activeElement?.getAttribute("aria-label");
  $("set-list").querySelectorAll("button").forEach((b) => { if (b.dataset.id === S.at && !q) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); });
  $("set-head").textContent = q ? "Kết quả tìm" : SECTIONS.find((s) => s[0] === S.at)[1];
  setBody.replaceChildren(...(q ? found(q) : PAGES[S.at]()).flat().filter(Boolean));
  if (open) setBody.querySelectorAll("details[data-name]").forEach((d) => { d.open = d.dataset.name === open; });
  setBody.scrollTop = top;
  if (focused && !setBox.contains(document.activeElement)) [...setBody.querySelectorAll("[aria-label]")].find((n) => n.getAttribute("aria-label") === focused)?.focus();
  drawBar();
}
function found(q) {
  const flat = (text) => text.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/g, "d"), want = flat(q);
  const fits = (...texts) => flat(texts.join(" ")).includes(want), out = [];
  for (const [id, name] of SECTIONS) {
    const rows = [...fieldsOf(id).filter((f) => fits(f.label, f.help, f.key)).map(fieldRow), ...(id === "code" ? S.data.code.fields.filter((f) => fits(...(CODE_LABELS[f.key] || []).slice(0, 2), f.key)).map(codeRow) : [])];
    if (id === "connect") S.data.mcp.connectors.filter((c) => fits(c.name, c.about)).forEach((c) => rows.push(row(c.name, c.about, button(c.server ? "Mở" : "Xem", () => go("connect", c.server)))));
    if (id === "skills") S.data.skills.filter((s) => fits(s.name, s.description)).forEach((s) => rows.push(row(s.name, s.description, button("Mở", () => go("skills", s.name)))));
    if (rows.length || fits(name)) out.push(group("", h("div", { class: "found-head" }, h("h3", {}, name), h("button", { type: "button", class: "quiet", "aria-label": `Mở phần ${name}`, onclick: () => go(id) }, "Mở phần này")), rows));
  }
  return out.length ? [...out, modelNames()] : [empty(`Không có cài đặt nào khớp «${q}».`)];
}
function go(id, open = "") {
  S.at = id;
  $("set-find").value = "";
  setBox.classList.add("inside");
  draw(open);
  setBody.scrollTop = 0;
  if (open) setBody.querySelector("details[open]")?.scrollIntoView({ block: "center" });
  $("set-head").focus();
}

async function openSettings(at = "", text = "") {
  if (setBox.open) return;
  S.left = false;
  if (at) S.at = at;
  setBox.classList.toggle("inside", Boolean(at));
  setBody.replaceChildren(h("p", { class: "set-empty" }, h("span", { class: "spin" })));
  $("set-head").textContent = SECTIONS.find((s) => s[0] === S.at)[1];
  setBox.showModal();
  ($("set-list").querySelector(`[data-id="${S.at}"]`) || $("set-find")).focus();
  try {
    S.data = await api("settings.get");
    draw();
    if (text) said(text);
  } catch (err) { setBody.replaceChildren(h("p", { class: "set-warn" }, `Không mở được cài đặt: ${err.message}`), button("Thử lại", () => { setBox.close(); openSettings(at); })); }
}
/** Closes, unless something is not saved: then it says so first. True when it is closed. */
function shut() {
  if (pending() && !S.left) { S.left = true; said(`Bạn chưa lưu ${pending()} thay đổi. Đóng lần nữa để bỏ.`, true); return false; }
  S.env = {}; S.code = {};
  if (S.waits) api("settings.connectStop").catch(() => {});
  setBox.close();
  return true;
}
$("set-list").append(...SECTIONS.map(([id, name, shape]) => h("button", { type: "button", class: "row", "data-id": id, onclick: () => go(id) }, pic(shape), h("span", {}, name))));
$("set-find").oninput = () => { if (S.data) { setBox.classList.toggle("inside", !narrow.matches || Boolean($("set-find").value.trim())); draw(); } };
$("set-back").onclick = () => { setBox.classList.remove("inside"); $("set-find").value = ""; draw(); $("set-list").querySelector(`[data-id="${S.at}"]`).focus(); };
$("set-close").onclick = $("set-shut").onclick = shut;
setBox.addEventListener("cancel", (e) => { e.preventDefault(); shut(); });
setBox.addEventListener("mousedown", (e) => { if (e.target === setBox) shut(); });
$("set-list").addEventListener("keydown", (e) => {
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  const all = [...$("set-list").querySelectorAll("button")], at = all.indexOf(document.activeElement);
  e.preventDefault();
  all[Math.max(0, Math.min(all.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)))].focus();
});
if (sessionStorage.settings) {                                    // this window waited for a restart
  openSettings(sessionStorage.settings, "Đã khởi động lại, mọi cài đặt đã có tác dụng.");
  delete sessionStorage.settings;
}
