// Agent Hub settings page (VS Code webview). Plain DOM, no framework.
const vscode = acquireVsCodeApi();
const app = document.getElementById("app");
let data = null;          // settings.get result
let vs = null;            // VS Code side settings
let current = document.body.dataset.section || vscode.getState()?.section || "overview";
let seq = 0;
const waiting = new Map();

const SECTIONS = [
  ["overview", "Tổng quan"],
  ["model", "Model & API"],
  ["code", "Code Agent"],
  ["mcp", "MCP"],
  ["workspace", "Workspace"],
  ["privacy", "Quyền riêng tư"],
  ["research", "Research"],
  ["media", "Ảnh & tài liệu"],
  ["telegram", "Telegram"],
  ["daily", "Việc hằng ngày"],
  ["reports", "Lượng dùng & kiểm tra"],
];
const CODE_LABELS = {
  approval_mode: ["Chế độ duyệt", "approve = luôn xin duyệt trước khi sửa"],
  model_strategy: ["Chiến lược model", "cheap: luôn model thường · hybrid: model mạnh khi cần · strong: luôn model mạnh"],
  max_repair_attempts: ["Số lần tự sửa lỗi", ""],
  max_rounds: ["Số vòng làm việc", "Sau mỗi patch agent có thể làm tiếp/hỏi bạn"],
  explore_rounds: ["Số lượt dùng công cụ", "read/grep/glob/run… trước khi đề xuất; 0 = tắt"],
  max_tool_calls: ["Giới hạn thao tác mỗi lần chạy", ""],
  max_llm_calls: ["Giới hạn request Gemini mỗi tác vụ", ""],
  max_context_chars: ["Giới hạn context (ký tự)", ""],
  auto_run_tests: ["Tự chạy kiểm tra và chạy thử", "pytest/ruff, tsc/eslint/npm test, go vet/test, cargo check, python main.py…"],
  command_timeout: ["Thời gian tối đa mỗi lệnh (giây)", ""],
  python_path: ["Python của dự án", "Trống = .venv của dự án, nếu không có thì Python của hub"],
  learn_skills: ["Học công thức sau khi thành công", "Ghi vào <project>/.hub/skills/"],
  auto_repair: ["Tự sửa lỗi sau khi bạn duyệt", "ruff/eslint --fix, bản sửa trong các file đã duyệt không hỏi lại; dừng khi lỗi lặp lại"],
  plan_branch: ["/code plan làm trên nhánh riêng", "Nhánh hub/<việc>, duyệt kế hoạch một lần rồi các bước tự áp dụng; tắt = mỗi bước hỏi duyệt"],
  plan_commits: ["Commit mỗi bước của kế hoạch", "Trên nhánh hub/…, mỗi bước xong là một commit (chỉ file bước đó sửa)"],
  web_research: ["Cho tra web khi đang sửa code", "Docs, thông báo lỗi lạ; tối đa 1 lần mỗi lượt, 1–2 request; chỉ gửi câu hỏi chung, không gửi code"],
};

// ---------------------------------------------------------------- helpers
function rpc(message) {
  const reqId = ++seq;
  return new Promise((resolve, reject) => {
    waiting.set(reqId, { resolve, reject });
    vscode.postMessage({ ...message, reqId });
  });
}
const call = (method, params = {}) => rpc({ type: "call", method, params });

window.addEventListener("message", (event) => {
  const msg = event.data;
  if (msg.type === "section") return select(msg.section);
  const pending = waiting.get(msg.reqId);
  if (!pending) return;
  waiting.delete(msg.reqId);
  if (msg.error) pending.reject(new Error(msg.error));
  else pending.resolve(msg.type === "data" ? msg : msg.result);
});

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "html") el.innerHTML = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
  }
  return el;
}

function toast(text, kind = "ok") {
  const el = h("div", { class: `toast ${kind}`, role: kind === "err" ? "alert" : "status" }, text);
  document.body.appendChild(el);
  setTimeout(() => el.remove(), kind === "err" ? 6000 : 2500);
}

function button(label, onclick, cls = "") {
  return h("button", { class: cls, onclick }, label);
}

async function busy(btn, fn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "…";
  try {
    return await fn();
  } catch (err) {
    toast(err.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

function row(label, help, control, extra) {
  const field = control?.matches?.("input, select, textarea") ? control : control?.querySelector?.("input, select, textarea");
  if (field && typeof label === "string" && !field.getAttribute("aria-label")) field.setAttribute("aria-label", label);
  return h("div", { class: "row" },
    h("div", { class: "label" }, h("div", { class: "name" }, label), help ? h("div", { class: "help" }, help) : null),
    h("div", { class: "control" }, control, extra || null));
}

function status(ok, yes, no) {
  return h("span", { class: `pill ${ok ? "on" : "off"}` }, ok ? yes : no);
}

function pathLine(path, actions = ["copy"]) {
  return h("div", { class: "path" }, h("code", {}, path),
    actions.includes("open") ? button("Mở", () => vscode.postMessage({ type: "openFile", path }), "link") : null,
    actions.includes("reveal") ? button("Hiện thư mục", () => vscode.postMessage({ type: "reveal", path }), "link") : null,
    actions.includes("copy") ? button("Chép", () => vscode.postMessage({ type: "copy", text: path }), "link") : null);
}

// ---------------------------------------------------------------- layout
async function load() {
  const msg = await rpc({ type: "load" });
  data = msg.data;
  vs = msg.vscode;
  render();
}

function select(section) {
  current = section;
  vscode.setState({ section });
  render();
}

function render() {
  if (!data) return;
  const nav = h("nav", { "aria-label": "Mục cài đặt" }, h("div", { class: "brand" }, "Agent Hub", h("span", { class: "ver" }, `v${data.overview.version}`)),
    ...SECTIONS.map(([id, label]) => h("button", { class: id === current ? "active" : "", "aria-current": id === current ? "page" : null, onclick: () => select(id) }, label)));
  const body = h("main", {});
  const builders = { overview, code: codeSection, mcp: mcpSection, reports, workspace: workspaceSection };
  (builders[current] || envSection)(body, current);
  const moved = nav.contains(document.activeElement) || app.querySelector("nav")?.contains(document.activeElement);
  app.replaceChildren(nav, body);
  if (moved) nav.querySelector(".active")?.focus();
}

// ---------------------------------------------------------------- telegram in the background
function telegramService(main) {
  const t = data.telegram || {};
  const box = h("div", { class: "tg-service" });
  const log = h("pre", { class: "report hidden" });
  const apply = (result) => {
    if (result.telegram) data.telegram = result.telegram;
    if (result.message) toast(result.message.split("\n")[0], /^(❌|⚠️|Chưa)/.test(result.message) ? "err" : "ok");
    const fresh = h("div", {});
    telegramService(fresh);
    box.replaceWith(...fresh.childNodes);
  };
  const act = (btn, action, params = {}) => busy(btn, async () => apply(await call("settings.telegram", { action, ...params })));

  box.append(h("h2", {}, "Chạy nền"));
  box.append(h("p", { class: "muted" },
    "Bot chạy ẩn như một chương trình riêng: không cần mở terminal hay VS Code, bị lỗi thì tự chạy lại. " +
    "Khoảng 100 MB RAM khi rảnh, không tốn request Gemini khi không có tin nhắn."));
  if (t.error) box.append(h("p", { class: "muted" }, "Không đọc được trạng thái: " + t.error));
  const state = t.background ? `Đang chạy nền${t.pid ? ` · pid ${t.pid}` : ""}${t.since ? ` · từ ${t.since}` : ""}`
    : t.running ? "Đang chạy trong terminal (hub-telegram)" : "Không chạy";
  const startBtn = button("Bật bot", () => act(startBtn, "start"), "primary");
  const stopBtn = button("Dừng bot", () => act(stopBtn, "stop"));
  const restartBtn = button("Khởi động lại", () => act(restartBtn, "restart"));
  box.append(row("Trạng thái", t.restarts ? `Đã tự chạy lại ${t.restarts} lần sau lỗi` : "",
    h("span", {}, status(t.running, state, state)),
    h("div", { class: "actions inline" }, t.running ? (t.background ? stopBtn : null) : startBtn, t.background ? restartBtn : null)));

  const toggle = h("input", { type: "checkbox", disabled: !t.supported });
  toggle.checked = !!t.autostart;
  toggle.onchange = () => busy(toggle, async () => {
    try {
      apply(await call("settings.telegram", { action: "autostart", on: toggle.checked }));
    } catch (err) {
      toggle.checked = !toggle.checked;
      throw err;
    }
  });
  box.append(row("Tự bật khi mở máy",
    t.supported ? "Bot tự chạy nền mỗi khi bạn đăng nhập (chỉ tài khoản của bạn, không cần quyền admin). " +
      (t.autostart_where ? "Đăng ký ở: " + t.autostart_where : "") : "Chưa hỗ trợ trên hệ điều hành này",
    h("label", { class: "switch" }, toggle, h("span", {}, t.autostart ? "Bật" : "Tắt"))));

  const logBtn = button("Xem log", () => busy(logBtn, async () => {
    const r = await call("settings.telegram", { action: "log", lines: 80 });
    log.textContent = r.text || "(chưa có log)";
    log.classList.remove("hidden");
  }), "link");
  box.append(row("Log", "Lần chạy trước giữ ở telegram.log.1", t.log ? pathLine(t.log, ["open", "copy"]) : h("span", {}), logBtn));
  box.append(log);
  box.append(h("p", { class: "muted" },
    "Sau khi đổi token hay user id bên dưới: bấm Khởi động lại. Dòng lệnh: hub telegram start | stop | status | autostart on/off."));
  main.append(box);
}

// ---------------------------------------------------------------- sections
function overview(main) {
  const o = data.overview;
  main.append(h("h1", {}, "Tổng quan"));
  main.append(h("div", { class: "cards" },
    h("div", { class: "card" }, h("div", { class: "k" }, "Gemini API key"), status(o.api_key, "Đã đặt", "Chưa đặt")),
    h("div", { class: "card" }, h("div", { class: "k" }, "Telegram bot"), status(o.telegram, "Đã cấu hình", "Chưa cấu hình"),
      o.telegram ? status(data.telegram?.running, data.telegram?.background ? "Đang chạy nền" : "Đang chạy", "Không chạy") : null),
    h("div", { class: "card" }, h("div", { class: "k" }, "MCP server đã kết nối"),
      h("span", { class: "pill" }, String(Object.values(data.mcp.servers).filter((s) => s.enabled).length))),
    h("div", { class: "card" }, h("div", { class: "k" }, "Python"), h("span", { class: "pill" }, o.python_version))));

  main.append(h("h2", {}, "Agent"));
  main.append(h("table", { class: "grid" },
    h("tr", {}, h("th", {}, "Agent"), h("th", {}, "Mô tả"), h("th", {}, "Model")),
    ...o.agents.map((a) => h("tr", {}, h("td", {}, h("code", {}, `/${a.name}`)), h("td", {}, a.description),
      h("td", {}, a.model, a.pinned ? "" : h("span", { class: "muted" }, " (pool)"))))));
  main.append(h("p", { class: "muted" }, "Pool: " + o.models.join(" → ")));

  main.append(h("h2", {}, "Đường dẫn"));
  main.append(row("Thư mục agent-hub", "", pathLine(o.hub_dir, ["reveal", "copy"])));
  main.append(row("File .env", o.env_exists ? "" : "Chưa có: lưu ở các mục cài đặt sẽ tạo file", pathLine(o.env_file, ["open", "copy"])));
  main.append(row("Dữ liệu (memory, lịch sử, log)", "", pathLine(o.data_dir, ["reveal", "copy"])));
  main.append(row("User memory", "Ghi chú dùng cho mọi dự án", pathLine(o.user_memory, ["open"])));
  main.append(row("Python", "", pathLine(o.python, ["copy"])));

  main.append(h("h2", {}, "Gói tuỳ chọn"));
  main.append(h("div", { class: "chips" }, ...Object.entries(o.packages).map(([name, ok]) => status(ok, `✓ ${name}`, `✗ ${name}`))));

  main.append(h("div", { class: "actions" },
    button("Chạy /doctor", () => select("reports")),
    button("Khởi động lại backend", () => vscode.postMessage({ type: "restart" })),
    button("Tải lại", () => load())));
}

function inputFor(field, onChange) {
  const kind = field.type;
  if (kind === "bool") {
    const value = field.value === "" ? "" : field.value;
    const sel = h("select", { onchange: (e) => onChange(e.target.value) },
      h("option", { value: "" }, "(mặc định)"), h("option", { value: "true" }, "Bật"), h("option", { value: "false" }, "Tắt"));
    sel.value = ["true", "1", "yes", "on"].includes(String(value).toLowerCase()) ? "true"
      : ["false", "0", "no", "off"].includes(String(value).toLowerCase()) ? "false" : "";
    return sel;
  }
  if (kind.startsWith("select:")) {
    const sel = h("select", { onchange: (e) => onChange(e.target.value) }, h("option", { value: "" }, "(mặc định)"),
      ...kind.slice(7).split("|").map((o) => h("option", { value: o }, o)));
    sel.value = field.value || "";
    return sel;
  }
  if (kind === "secret") {
    return h("input", { type: "password", placeholder: field.set ? `Đã đặt (${field.hint}) — nhập để thay` : "Chưa đặt",
      autocomplete: "off", oninput: (e) => onChange(e.target.value) });
  }
  if (kind === "model") {
    const listId = `models-${field.key}`;
    return h("span", {}, h("input", { value: field.value, list: listId, placeholder: "(dùng pool)", oninput: (e) => onChange(e.target.value) }),
      h("datalist", { id: listId }, ...data.overview.models.map((m) => h("option", { value: m }))));
  }
  return h("input", { value: field.value, type: kind === "int" ? "number" : "text", placeholder: "(mặc định)",
    oninput: (e) => onChange(e.target.value) });
}

function envSection(main, section) {
  const title = data.env_sections[section] || section;
  main.append(h("h1", {}, title));
  if (section === "telegram") telegramService(main);
  const fields = data.env.filter((f) => f.section === section);
  const changes = {};
  for (const field of fields) {
    const extra = field.effective !== undefined
      ? h("div", { class: "help" }, `Đang hiệu lực: ${field.effective}`) : null;
    main.append(row(field.label, field.help, inputFor(field, (v) => (changes[field.key] = v)), extra));
  }
  const save = button("Lưu vào .env", () => busy(save, async () => {
    if (!Object.keys(changes).length) return toast("Chưa thay đổi gì");
    const result = await call("settings.saveEnv", { values: changes });
    toast(`Đã lưu ${result.changed.length} mục · backend khởi động lại`);
    await load();
  }), "primary");
  main.append(h("div", { class: "actions" }, save,
    h("span", { class: "muted" }, "Ghi vào " + data.overview.env_file + " (bản cũ lưu ở .env.bak). Ô trống = dùng mặc định.")));
}

function workspaceSection(main) {
  envSection(main, "workspace");
  main.append(h("h2", {}, "VS Code"));
  main.append(row("Folder đang mở", "Agent làm việc trong các folder này khi dùng từ VS Code",
    h("div", {}, ...(vs.folders.length ? vs.folders.map((f) => pathLine(f, ["copy"])) : [h("span", { class: "muted" }, "(chưa mở folder nào)")]))));
  const extra = [...vs.extraWorkspaceRoots];
  const list = h("div", {});
  const draw = () => list.replaceChildren(...extra.map((p, i) => h("div", { class: "path" }, h("code", {}, p),
    button("Bỏ", () => { extra.splice(i, 1); draw(); }, "link"))), button("+ Thêm thư mục", async () => {
    const picked = await rpc({ type: "pickFolder" });
    if (picked.path) { extra.push(picked.path); draw(); }
  }, "link"));
  draw();
  main.append(row("Thư mục thêm (agentHub.extraWorkspaceRoots)", "Cho phép agent làm việc ngoài các folder đang mở", list));
  const py = h("input", { value: vs.pythonPath, placeholder: "python trên PATH" });
  main.append(row("Python chạy hub (agentHub.pythonPath)", "", py,
    button("Chọn…", async () => { const r = await rpc({ type: "pickFile" }); if (r.path) py.value = r.path; }, "link")));
  const save = button("Lưu cài đặt VS Code", () => busy(save, async () => {
    await rpc({ type: "saveVscode", values: { extraWorkspaceRoots: extra, pythonPath: py.value.trim() } });
    toast("Đã lưu · backend khởi động lại");
    await load();
  }), "primary");
  main.append(h("div", { class: "actions" }, save));

  const created = data.overview.created_projects;
  main.append(h("h2", {}, "Thư mục đã cho phép"));
  main.append(h("p", { class: "muted" }, "Hub tự nhớ: folder mở trong VS Code, thư mục bạn cho phép khi được hỏi, dự án do Code Agent tạo. Dùng chung cho CLI, Telegram, VS Code. Quên = agent không được làm việc ở đó nữa (file không bị đụng tới)."));
  if (!created.length) main.append(h("p", { class: "muted" }, "Chưa có."));
  for (const path of created) {
    main.append(h("div", { class: "path" }, h("code", {}, path),
      button("Mở trong cửa sổ mới", () => vscode.postMessage({ type: "openFolder", path }), "link"),
      button("Quên", async () => {
        const r = await call("settings.forgetProject", { path });
        data.overview = r.overview;
        render();
      }, "link")));
  }
}

function codeSection(main) {
  const code = data.code;
  main.append(h("h1", {}, "Code Agent"));
  for (const w of code.warnings || []) main.append(h("div", { class: "warn" }, w));
  const changes = {};
  for (const f of code.fields) {
    const [label, help] = CODE_LABELS[f.key] || [f.key, ""];
    let control;
    if (f.type === "bool") {
      control = h("input", { type: "checkbox", onchange: (e) => (changes[f.key] = e.target.checked) });
      control.checked = !!f.value;
    } else if (f.type === "select") {
      control = h("select", { onchange: (e) => (changes[f.key] = e.target.value) }, ...f.options.map((o) => h("option", { value: o }, o)));
      control.value = f.value;
    } else if (f.type === "readonly") {
      control = h("code", {}, f.value);
    } else if (f.type === "int") {
      control = h("span", {}, h("input", { type: "number", min: f.min, max: f.max, value: f.value,
        oninput: (e) => (changes[f.key] = e.target.value) }), h("span", { class: "muted" }, ` ${f.min}–${f.max}`));
    } else {
      control = h("input", { value: f.value, placeholder: "(trống)", oninput: (e) => (changes[f.key] = e.target.value) });
    }
    main.append(row(label, f.help || help, control));
  }
  const save = button("Lưu", () => busy(save, async () => {
    if (!Object.keys(changes).length) return toast("Chưa thay đổi gì");
    const r = await call("settings.saveCode", { values: changes });
    data.code = r.code;
    toast("Đã lưu (áp dụng từ lần /code tiếp theo)");
    render();
  }), "primary");
  main.append(h("div", { class: "actions" }, save, pathLine(code.path, ["open"])));
}

function mcpSection(main) {
  const m = data.mcp;
  main.append(h("h1", {}, "MCP"));
  main.append(h("p", { class: "muted" },
    "Kết nối Agent Hub với các MCP server (GitHub, file system, database…), hoặc dùng Agent Hub làm MCP server cho Claude Code, Cursor."));

  main.append(h("h2", {}, "Server Agent Hub kết nối tới"));
  main.append(h("p", { class: "muted" },
    "Agent Chat tự dùng tool của các server đang bật khi câu hỏi cần (vd \"xem issue mới trên github\"). " +
    "Trước mỗi lần gọi, bạn được hỏi Cho phép / Luôn cho phép / Bỏ qua."));
  const names = Object.keys(m.servers);
  if (!names.length) main.append(h("p", { class: "muted" }, "Chưa có server nào."));
  for (const name of names) main.append(serverCard(name, m.servers[name]));
  main.append(h("div", { class: "actions" },
    button("+ Thêm server", () => editServer(main, "", { command: "", args: [], env: {}, enabled: true })),
    ...m.imports.map((src) => button(`Nhập từ ${src}`, async (e) => busy(e.target, async () => {
      const r = await call("settings.mcpImport", { source: src });
      data.mcp = r.mcp;
      toast(r.mcp.added?.length ? `Đã nhập ${r.mcp.added.length} server (đang tắt)` : "Không có server mới");
      render();
    }))),
    pathLine(m.path, ["open"])));

  main.append(h("h2", {}, "Dùng Agent Hub làm MCP server"));
  if (!m.server_ready) main.append(h("div", { class: "warn" }, "Cần gói `mcp`: ", h("code", {}, m.install)));
  main.append(row("Claude Code", "Chạy lệnh này trong terminal", pathLine(m.as_server.claude_code, ["copy"])));
  const json = JSON.stringify(m.as_server.json, null, 2);
  main.append(row("Claude Desktop / Cursor", "Thêm vào file cấu hình MCP", h("div", {}, h("pre", {}, json),
    button("Chép JSON", () => vscode.postMessage({ type: "copy", text: json }), "link"))));
}

function toolInfo(s) {
  if (!s.enabled) return h("span", { class: "muted" }, "Đang tắt: agent không dùng.");
  if (s.tools === null || s.tools === undefined) {
    return h("span", { class: "muted" }, "Chưa liệt kê tool: agent sẽ tự kết nối lần đầu, hoặc bấm Kiểm tra kết nối.");
  }
  return h("span", { class: "muted" }, `${s.tools.length} tool agent dùng được`);
}

function serverCard(name, s) {
  const result = h("div", { class: "test" });
  const info = h("div", { class: "server-info" }, toolInfo(s));
  const allowed = s.allowed_tools || [];
  const allowRow = allowed.length ? h("div", { class: "server-info" },
    h("span", { class: "muted" }, "Luôn cho phép: "), ...allowed.map((t) => h("code", {}, t)),
    button("Hỏi lại trước khi gọi", async () => {
      const r = await call("settings.mcpSave", { name, entry: { ...s, allowed_tools: [] }, old_name: name });
      data.mcp = r.mcp;
      toast("Sẽ hỏi lại trước mỗi lần gọi tool");
      render();
    }, "link")) : null;
  const card = h("div", { class: "server" },
    h("div", { class: "server-head" },
      h("label", { class: "switch" }, (() => {
        const box = h("input", { type: "checkbox", onchange: async (e) => {
          try {
            const r = await call("settings.mcpSave", { name, entry: { ...s, enabled: e.target.checked }, old_name: name });
            data.mcp = r.mcp;
            s = r.mcp.servers[name] || s;
            info.replaceChildren(toolInfo(s));
            toast(e.target.checked ? `Đã bật ${name}` : `Đã tắt ${name}`);
          } catch (err) { toast(err.message, "err"); e.target.checked = !e.target.checked; }
        } });
        box.checked = !!s.enabled;
        box.disabled = s.source === "env";
        return box;
      })(), h("b", {}, name)),
      h("span", { class: "muted mono" }, s.url ? s.url : [s.command, ...(s.args || [])].join(" ")),
      s.source === "env" ? h("span", { class: "pill" }, "từ HUB_MCP_SERVERS") : null),
    info, allowRow,
    h("div", { class: "server-actions" },
      button("Kiểm tra kết nối", (e) => busy(e.target, async () => {
        const r = await call("settings.mcpTest", { name });
        data.mcp = r.mcp;
        if (r.mcp.servers[name]) info.replaceChildren(toolInfo(r.mcp.servers[name]));
        showTest(result, r.test);
      })),
      s.source === "env" ? null : button("Sửa", () => editServer(card, name, s), "link"),
      s.source === "env" ? null : button("Xoá", async () => {
        const r = await call("settings.mcpDelete", { name });
        data.mcp = r.mcp;
        render();
      }, "link danger")),
    result);
  return card;
}

function showTest(box, t) {
  if (!t.ok) {
    box.replaceChildren(h("div", { class: "warn" }, `✗ Không kết nối được (${t.seconds}s): `, h("pre", {}, t.error)));
    return;
  }
  box.replaceChildren(h("div", { class: "okbox" }, `✓ Kết nối được ${t.server || ""} · ${t.tools.length} tool · ${t.seconds}s`),
    h("ul", { class: "tools" }, ...t.tools.map((tool) => h("li", {}, h("code", {}, tool.name), tool.description ? ` — ${tool.description}` : ""))));
}

function editServer(anchor, name, s) {
  document.querySelector(".editor")?.remove();
  const kind = h("select", {}, h("option", { value: "stdio" }, "Chạy local (stdio)"), h("option", { value: "http" }, "HTTP (url)"));
  kind.value = s.url ? "http" : "stdio";
  const nameIn = h("input", { value: name, placeholder: "vd github" });
  const command = h("input", { value: s.command || "", placeholder: "vd npx hoặc uvx hoặc đường dẫn python.exe" });
  const args = h("input", { value: (s.args || []).join(" "), placeholder: "vd -y @modelcontextprotocol/server-github" });
  const env = h("textarea", { rows: 3, placeholder: "KEY=value (mỗi dòng một biến)" },
    Object.entries(s.env || {}).map(([k, v]) => `${k}=${v}`).join("\n"));
  const url = h("input", { value: s.url || "", placeholder: "https://…/mcp" });
  const headers = h("textarea", { rows: 2, placeholder: "Authorization=Bearer … (mỗi dòng một header)" },
    Object.entries(s.headers || {}).map(([k, v]) => `${k}=${v}`).join("\n"));
  const stdioRows = h("div", {}, row("Lệnh", "", command), row("Tham số", "Cách nhau bằng dấu cách", args), row("Biến môi trường", "Token/API key cho server", env));
  const httpRows = h("div", {}, row("URL", "", url), row("Header", "", headers));
  const sync = () => { stdioRows.hidden = kind.value !== "stdio"; httpRows.hidden = kind.value !== "http"; };
  kind.onchange = sync;
  sync();
  const pairs = (text) => Object.fromEntries(text.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
    const i = l.indexOf("=");
    return i < 0 ? [l, ""] : [l.slice(0, i).trim(), l.slice(i + 1).trim()];
  }));
  const entry = () => kind.value === "http"
    ? { url: url.value.trim(), headers: pairs(headers.value), enabled: s.enabled !== false }
    : { command: command.value.trim(), args: args.value.trim() ? args.value.trim().split(/\s+/) : [], env: pairs(env.value), enabled: s.enabled !== false };
  const result = h("div", { class: "test" });
  const test = button("Kiểm tra", () => busy(test, async () => {
    const r = await call("settings.mcpTest", { name: nameIn.value.trim() || "test", entry: entry() });
    showTest(result, r.test);
  }));
  const save = button("Lưu", () => busy(save, async () => {
    const r = await call("settings.mcpSave", { name: nameIn.value.trim(), entry: entry(), old_name: name });
    data.mcp = r.mcp;
    toast("Đã lưu server MCP");
    render();
  }), "primary");
  const box = h("div", { class: "editor" }, h("h3", {}, name ? `Sửa ${name}` : "Thêm MCP server"),
    row("Tên", "", nameIn), row("Kiểu", "", kind), stdioRows, httpRows,
    h("div", { class: "actions" }, save, test, button("Huỷ", () => box.remove(), "link")), result);
  anchor.appendChild(box);
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function reports(main) {
  main.append(h("h1", {}, "Lượng dùng & kiểm tra"));
  const out = h("pre", { class: "report" }, "Chọn một báo cáo.");
  const show = (name, label) => button(label, (e) => busy(e.target, async () => {
    out.textContent = "Đang chạy…";
    const r = await call("settings.report", { name });
    out.textContent = r.text;
  }));
  main.append(h("div", { class: "actions" }, show("usage", "Lượng dùng hôm nay"), show("privacy", "Dữ liệu đã gửi đi"),
    show("doctor", "Kiểm tra cài đặt (/doctor)")), out);
}

load().catch((err) => {
  app.replaceChildren(h("div", { class: "warn" }, "Không tải được cài đặt: " + err.message),
    button("Thử lại", () => location.reload()));
});
