/* Text to HTML: markdown, coloured code, code changes. Everything from the hub is escaped; nothing here talks to the server. */
"use strict";

const esc = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const ICONS = {
  pen: '<path d="M12 20h8"/><path d="M15.5 4.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4z"/>',
  search: '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5"/>',
  panel: '<rect x="4" y="5" width="16" height="14" rx="2.5"/><path d="M9.5 5v14"/>',
  slash: '<rect x="4" y="4" width="16" height="16" rx="4"/><path d="m10 16 4-8"/>',
  sun: '<circle cx="12" cy="12" r="3.6"/><path d="M12 4v1.5M12 18.5V20M4 12h1.5M18.5 12H20M6.3 6.3l1.1 1.1M16.6 16.6l1.1 1.1M6.3 17.7l1.1-1.1M16.6 7.4l1.1-1.1"/>',
  moon: '<path d="M19 14.5A7.5 7.5 0 0 1 9.5 5a7.5 7.5 0 1 0 9.5 9.5z"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="1.5" fill="currentColor"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  folder: '<path d="M4 7.5A1.5 1.5 0 0 1 5.5 6h4l2 2h7A1.5 1.5 0 0 1 20 9.5v7a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 16.5z"/>',
  chat: '<path d="M5 6.5A1.5 1.5 0 0 1 6.5 5h11A1.5 1.5 0 0 1 19 6.5v8a1.5 1.5 0 0 1-1.5 1.5H11l-4 3.5V16h-.5A1.5 1.5 0 0 1 5 14.5z"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  trash: '<path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12"/>',
  copy: '<rect x="9" y="9" width="10" height="10" rx="2"/><path d="M15 9V6.5A1.5 1.5 0 0 0 13.5 5h-7A1.5 1.5 0 0 0 5 6.5v7A1.5 1.5 0 0 0 6.5 15H9"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10a5.5 5.5 0 0 1 0 11h-3"/>',
  file: '<path d="M7 4h7l4 4v11a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/><path d="M14 4v4h4"/>',
  chevron: '<path d="m7 10 5 5 5-5"/>',
  retry: '<path d="M19 12a7 7 0 1 1-2-4.9"/><path d="M19.5 4v4h-4"/>',
  music: '<path d="M9 17.5V6l10-2v11.5"/><circle cx="6.8" cy="17.5" r="2.2"/><circle cx="16.8" cy="15.5" r="2.2"/>',
  bell: '<path d="M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 1H5z"/><path d="M10.5 20h3"/>',
  screen: '<rect x="4" y="5" width="16" height="11" rx="1.5"/><path d="M9 20h6M12 16v4"/>',
  bug: '<path d="M8 11.5a4 4 0 0 1 8 0V15a4 4 0 0 1-8 0z"/><path d="M9.5 8 8 5.5M14.5 8 16 5.5M4.5 9.5 8 11M4.5 13.5H8M5 18l3-1.5M19.5 9.5 16 11M19.5 13.5H16M19 18l-3-1.5"/>',
  play: '<path d="M8 5.5v13l10.5-6.5z"/>',
  book: '<path d="M5 5.5A1.5 1.5 0 0 1 6.5 4H18v13H6.5A1.5 1.5 0 0 0 5 18.5z"/><path d="M5 18.5A1.5 1.5 0 0 0 6.5 20H18v-3"/>',
  gear: '<circle cx="12" cy="12" r="2.8"/><path d="M12 4v2.4M12 17.6V20M4 12h2.4M17.6 12H20M6.3 6.3 8 8M16 16l1.7 1.7M6.3 17.7 8 16M16 8l1.7-1.7"/><circle cx="12" cy="12" r="5.6"/>',
  key: '<circle cx="8" cy="15" r="3.8"/><path d="m11 12 8-8M16 7l2.5 2.5"/>',
  plug: '<path d="M9 4v4M15 4v4M7 8h10v3.5a5 5 0 0 1-10 0zM12 16.5V20"/>',
  puzzle: '<path d="M5 8.5h4V7a2 2 0 1 1 4 0v1.5h4.5V13H19a2 2 0 1 1 0 4h-1.5v3H5z"/>',
  spark: '<path d="m12 4 1.8 5.2L19 11l-5.2 1.8L12 18l-1.8-5.2L5 11l5.2-1.8z"/><path d="M18.5 16.5v3M17 18h3"/>',
  keep: '<path d="M7 4.5h10V20l-5-3.6L7 20z"/>',
  code: '<path d="m8.5 8-4 4 4 4M15.5 8l4 4-4 4M13.5 5.5l-3 13"/>',
  shield: '<path d="m12 4 6.5 2.4v5c0 4-2.7 6.7-6.5 8.2-3.8-1.5-6.5-4.2-6.5-8.2v-5z"/><path d="m9.3 11.8 2 2 3.4-3.6"/>',
  globe: '<circle cx="12" cy="12" r="7.5"/><path d="M4.5 12h15M12 4.5c2.3 2.2 3.4 4.7 3.4 7.5s-1.1 5.3-3.4 7.500c-2.3-2.2-3.4-4.7-3.4-7.500S9.7 6.7 12 4.500z"/>',
  send: '<path d="M20 4.5 3.5 11l6 2.500L12 20zM9.5 13.5 20 4.5"/>',
  save: '<ellipse cx="12" cy="6.5" rx="6.5" ry="2.5"/><path d="M5.5 6.500v11c0 1.4 2.9 2.5 6.5 2.500s6.5-1.1 6.5-2.500v-11M5.5 12c0 1.4 2.9 2.5 6.5 2.500s6.5-1.1 6.5-2.5"/>',
  pulse: '<path d="M4 12h4l2.5-6 3.5 12 2.3-6H20"/>',
  back: '<path d="M19 12H5M11 6l-6 6 6 6"/>',
};
const icon = (name) => `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ""}</svg>`;

// ------------------------------------------------------------------ coloured code
const WORDS = {
  c: "async await break case catch class const continue default delete do else enum export extends false finally for from function if implements import in instanceof interface let new null of package private protected public return static struct super switch this throw true try type typeof undefined var void while yield int float double char bool boolean long short unsigned string using namespace virtual override final abstract func fn mut impl match pub use mod self go defer chan range map nil",
  py: "and as assert async await break class continue def del elif else except False finally for from global if import in is lambda None nonlocal not or pass raise return True try while with yield match case self",
  sh: "if then else elif fi for do done while until case esac function in return exit export local set unset echo cd",
  sql: "select from where insert into values update set delete create table drop alter join left right inner outer on as and or not null order by group having limit distinct union all primary key references index",
};
const FAMILY = { python: "py", py: "py", bash: "sh", sh: "sh", shell: "sh", powershell: "sh", ps1: "sh", bat: "sh", cmd: "sh", yaml: "sh", yml: "sh", toml: "sh", ini: "sh", ruby: "py", rb: "py", sql: "sql", html: "tag", xml: "tag", svg: "tag", vue: "tag", diff: "diff" };
const EXT = { js: "js", mjs: "js", ts: "ts", tsx: "ts", jsx: "js", py: "python", html: "html", css: "css", json: "json", sh: "sh", ps1: "ps1", sql: "sql", yml: "yaml", yaml: "yaml", toml: "toml", xml: "xml", svg: "svg", java: "java", c: "c", cpp: "cpp", cs: "cs", go: "go", rs: "rust", php: "php", rb: "rb" };
const PATTERNS = {
  c: /(\/\/[^\n]*|\/\*[\s\S]*?(?:\*\/|$))|("(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|`(?:\\.|[^`\\])*`?)|(\b\d[\w.]*\b|#[0-9a-fA-F]{3,8}\b)|([A-Za-z_$][\w$]*)(?=(\s*\())?/g,
  py: /(#[^\n]*)|("""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?)|(\b\d[\w.]*\b)|([A-Za-z_]\w*)(?=(\s*\())?/g,
  sql: /(--[^\n]*|\/\*[\s\S]*?(?:\*\/|$))|('(?:''|[^'])*'?|"[^"\n]*"?)|(\b\d[\w.]*\b)|([A-Za-z_]\w*)(?=(\s*\())?/g,
};
PATTERNS.sh = PATTERNS.py;
const SETS = Object.fromEntries(Object.entries(WORDS).map(([k, v]) => [k, new Set(v.split(" "))]));

function colour(code, lang) {
  lang = String(lang || "").toLowerCase();
  if (!lang || ["text", "txt", "plaintext", "markdown", "md", "console", "output"].includes(lang) || code.length > 60000) return esc(code);
  const family = FAMILY[lang] || "c";
  if (family === "diff") {
    return code.split("\n").map((l) => (l[0] === "+" ? `<span class="t-add">${esc(l)}</span>` : l[0] === "-" ? `<span class="t-del">${esc(l)}</span>` : esc(l))).join("\n");
  }
  if (family === "tag") {
    return code.replace(/(<!--[\s\S]*?(?:-->|$))|(<\/?)([\w:-]+)((?:\s+[^\s=>]+(?:=(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)(\s*\/?>)?|([^<]+|<)/g, (all, comment, open, name, attrs, end, rest) => {
      if (comment) return `<span class="t-com">${esc(comment)}</span>`;
      if (rest !== undefined) return esc(rest);
      const inside = (attrs || "").replace(/([^\s=]+)(=)?("[^"]*"|'[^']*'|[^\s>]+)?/g, (_a, key, eq, value) => `<span class="t-fn">${esc(key)}</span>${eq || ""}${value ? `<span class="t-str">${esc(value)}</span>` : ""}`);
      return `${esc(open)}<span class="t-key">${esc(name)}</span>${inside}${esc(end || "")}`;
    });
  }
  const words = SETS[family] || SETS.c;
  let out = "", last = 0;
  for (const m of code.matchAll(PATTERNS[family] || PATTERNS.c)) {
    out += esc(code.slice(last, m.index));
    const [all, comment, string, number, word, call] = m;
    const known = word && words.has(family === "sql" ? word.toLowerCase() : word);
    const cls = comment ? "t-com" : string ? "t-str" : number ? "t-num" : known ? "t-key" : call !== undefined ? "t-fn" : "";
    out += cls ? `<span class="${cls}">${esc(all)}</span>` : esc(all);
    last = m.index + all.length;
  }
  return out + esc(code.slice(last));
}

function codeBlock(code, lang) {
  return `<div class="code"><div class="code-bar"><span>${esc(lang || "code")}</span><button class="quiet" data-act="copy-code">${icon("copy")}<span>Sao chép</span></button></div>` +
    `<pre><code>${colour(code.replace(/\n$/, ""), lang)}</code></pre></div>`;
}

// ------------------------------------------------------------------ markdown
const md = window.markdownit({ html: false, linkify: true, breaks: true, typographer: false });
md.validateLink = (url) => /^(https?:|mailto:)/i.test(url);
md.renderer.rules.fence = (tokens, i) => codeBlock(tokens[i].content, (tokens[i].info || "").trim().split(/\s+/)[0]);
md.renderer.rules.code_block = (tokens, i) => codeBlock(tokens[i].content, "");
md.renderer.rules.image = (tokens, i) => esc(tokens[i].content);                       // no pictures from the internet
md.renderer.rules.table_open = () => '<div class="table"><table>';
md.renderer.rules.table_close = () => "</table></div>";
const render = (text) => md.render(String(text ?? ""));

// ------------------------------------------------------------------ changes to files
/** Added and removed lines with their numbers, from the lines of a unified diff. */
function changeTable(change) {
  const lang = EXT[(change.path.split(".").pop() || "").toLowerCase()] || "";
  let before = 0, after = 0;
  const rows = change.diff.map((line) => {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (hunk) {
      const first = !before && !after;
      before = Number(hunk[1]);
      after = Number(hunk[2]);
      return first ? "" : '<div class="d-gap">⋯</div>';
    }
    if (line[0] === "\\") return "";
    const mark = line[0] === "+" ? "add" : line[0] === "-" ? "del" : "same";
    const number = mark === "del" ? before : after;
    if (mark !== "add") before += 1;
    if (mark !== "del") after += 1;
    return `<div class="d-${mark}"><i>${number || ""}</i><b>${mark === "add" ? "+" : mark === "del" ? "−" : " "}</b><span>${colour(line.slice(1), lang) || " "}</span></div>`;
  });
  return `<div class="diff">${rows.join("")}${change.more ? `<div class="d-gap">còn ${change.more} dòng nữa không hiện ở đây</div>` : ""}</div>`;
}

function changesView(changes) {
  return changes.map((c, i) => `<details class="change"${i < 3 && c.diff.length <= 400 ? " open" : ""}><summary>${icon("file")}<span class="c-path">${esc(c.path)}</span>` +
    `${c.action === "create" ? '<span class="c-new">file mới</span>' : c.action === "delete" ? '<span class="c-del">xoá file</span>' : ""}` +
    `<span class="c-add">+${Number(c.added) || 0}</span><span class="c-del">−${Number(c.removed) || 0}</span></summary>${changeTable(c)}</details>`).join("");
}

/** What the Code Agent says about a patch, without the parts the page shows better (files, "y = áp dụng"). */
function approvalText(text) {
  const kept = [];
  for (const line of String(text).split(/\nDiff:\n/)[0].split("\n")) {
    if (/^CODE AGENT · |^Project: |^📁 Tạo dự án MỚI|^\(thư mục chưa tồn tại|^File bị ảnh hưởng:|^\s+[+~] \S|^Trả lời: /.test(line)) continue;
    kept.push(line.replace(/^(Phân tích|Kế hoạch|Rủi ro|Cảnh báo|Việc của vòng này):/, "**$1:**"));
  }
  return kept.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}
