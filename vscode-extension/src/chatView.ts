import { randomBytes, randomUUID } from "crypto";
import * as path from "path";
import * as vscode from "vscode";
import { Backend } from "./backend";
import { DiffReview } from "./diff";
import { editorContext } from "./editorContext";
import { HubEvent, QuestionEvent } from "./protocol";

const CHAT_KEY = "agentHub.chatId";
const MAX_LISTED_FILES = 4000;
const FILE_EXCLUDE = "**/{node_modules,.git,.venv,venv,__pycache__,dist,build,out,.next,.hub}/**";

type WebviewMessage = {
  type: string;
  text?: string;
  includeFile?: boolean;
  attachments?: string[];
  path?: string;
  dataUrl?: string;
  mime?: string;
  uris?: string[];
  id?: string;
  accept?: boolean;
};

const STOP_GRACE_MS = 8_000;                // a stopped turn ends by itself; after this the backend is restarted
const INBOX_POLL_MS = 20_000;               // how often the panel asks for /schedule results

/** The chat panel: webview UI on one side, `hub-serve` on the other. */
export class ChatView implements vscode.WebviewViewProvider, vscode.Disposable {
  static readonly id = "agentHub.chat";
  private view: vscode.WebviewView | undefined;
  private busy = false;
  private runId = 0;                                        // which run a late "kill it" timer belongs to
  private question: QuestionEvent | undefined;
  private lastRoot?: string;               // project of the last approval: resolves file links in replies
  private inboxTimer: ReturnType<typeof setInterval> | undefined;
  private readonly listeners: vscode.Disposable[] = [];

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly backend: Backend,
    private readonly diff: DiffReview,
    private readonly openSettings: () => void = () => undefined,
  ) {
    const update = () => this.postActiveFile();
    this.listeners.push(
      vscode.window.onDidChangeActiveTextEditor(update),
      vscode.window.onDidChangeTextEditorSelection(debounce(update, 250)),
    );
  }

  private get chatId(): string {
    let id = this.context.workspaceState.get<string>(CHAT_KEY);
    if (!id) {
      id = randomUUID();
      void this.context.workspaceState.update(CHAT_KEY, id);
    }
    return id;
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    const media = vscode.Uri.joinPath(this.context.extensionUri, "media");
    view.webview.options = { enableScripts: true, localResourceRoots: [media] };
    view.webview.html = this.html(view.webview, media);
    view.webview.onDidReceiveMessage((msg: WebviewMessage) => void this.onMessage(msg));
    // Results of /schedule jobs (run by this backend or the Telegram bot): shown here while the panel is open.
    if (!this.inboxTimer) {
      this.inboxTimer = setInterval(() => void this.checkInbox(), INBOX_POLL_MS);
      this.listeners.push({ dispose: () => clearInterval(this.inboxTimer) });
    }
  }

  private async checkInbox(): Promise<void> {
    if (!this.view) return;
    let items: { title: string; text: string }[] = [];
    try {
      items = (await this.backend.call("schedules.inbox", { chat: this.chatId })).items ?? [];
    } catch {
      return;                                              // backend restarting: try again on the next tick
    }
    for (const item of items) {
      this.post({ type: "reply", agent: "schedule", text: `**${item.title}**\n\n${item.text}`, cost: "", models: [] });
      void vscode.window.showInformationMessage(`Agent Hub: ${item.title} — ${item.text.replace(/[*`_]/g, "").split("\n")[0].slice(0, 120)}`, "Xem")
        .then((choice) => { if (choice) void vscode.commands.executeCommand(`${ChatView.id}.focus`); });
    }
  }

  private post(message: object): void {
    void this.view?.webview.postMessage(message);
  }

  private async onMessage(msg: WebviewMessage): Promise<void> {
    switch (msg.type) {
      case "ready":
        return this.restore();
      case "send":
        return this.send(msg.text ?? "", msg.includeFile ?? true, false, msg.attachments ?? []);
      case "answer":
        return msg.text ? this.answer(msg.text) : undefined;
      case "showDiff":
        return this.showDiff();
      case "newChat":
        return this.newChat();
      case "openSettings":
        return this.openSettings();
      case "cancel":
        return this.cancel();
      case "hint":
        return msg.text ? this.hint(msg.text) : undefined;
      case "pickFiles":
        return this.pickFiles();
      case "listFiles":
        return this.listFiles();
      case "pasteImage":
        return this.savePastedImage(msg.dataUrl ?? "", msg.mime ?? "image/png");
      case "dropUris":
        return this.attachUris(msg.uris ?? []);
      case "openFile":
        return msg.path ? this.openFile(msg.path) : undefined;
      case "copy":
        await vscode.env.clipboard.writeText(msg.text ?? "");
        return;
      case "insert":
        return this.insert(msg.text ?? "");
      case "memory":
        return msg.id ? this.decideMemory(msg.id, msg.accept === true) : undefined;
    }
  }

  /** Reload history, commands and any question still waiting (editor restarted, panel reopened). */
  private async restore(): Promise<void> {
    this.post({ type: "busy", value: this.busy });
    this.postActiveFile();
    try {
      const commands = await this.backend.call("commands", {});
      this.post({ type: "commands", items: commands.commands ?? [] });
      const history = await this.backend.call("history", { chat: this.chatId });
      this.post({ type: "history", items: history.history ?? [] });
      const pending = await this.backend.call("pending", { chat: this.chatId });
      if (pending.question) this.onQuestion(pending.question);
    } catch (err) {
      this.post({ type: "error", message: (err as Error).message });
    }
  }

  async send(text: string, includeFile: boolean, forceSelection = false, attachments: string[] = []): Promise<void> {
    if (this.busy) return;
    const question = this.question;
    if (question) {
      // "y" to a patch goes through answer() (unsaved-file checks). Anything else is sent as a message:
      // the backend treats a short reply as the answer and a new request as "skip the question".
      if ((question.kind === "approval" || question.kind === "command" || question.kind === "tool") && !attachments.length && /^(y|yes|có|ok)$/i.test(text.trim())) {
        return this.answer(text);
      }
      this.question = undefined;
      if (question.kind === "approval") void this.diff.closeTabs();
    }
    const ctx = editorContext(includeFile, forceSelection);
    this.post({
      type: "user", text,
      file: ctx.file ? vscode.workspace.asRelativePath(ctx.file) : undefined,
      lines: ctx.selection ? `${ctx.selection.start_line}-${ctx.selection.end_line}` : undefined,
      attachments: attachments.map((a) => path.basename(a)),
    });
    await this.run("send", { chat: this.chatId, text, attachments, ...ctx });
  }

  /** The user's answer to a memory suggestion: the backend saves it (accept) or never offers it again. */
  private async decideMemory(id: string, accept: boolean): Promise<void> {
    try {
      const result = await this.backend.call("memory", { id, accept });
      this.post({ type: "memoryDone", id, text: String((result as { text?: string }).text ?? "") });
    } catch (err) {
      this.post({ type: "error", message: (err as Error).message });
    }
  }

  /** A hint for the agent that is working now: it skips the queue and is read before the agent's next step. */
  /** Stop the running turn at its next safe point; only a backend that does not answer is killed. */
  private async cancel(): Promise<void> {
    if (!this.busy) return;
    const run = this.runId;
    setTimeout(() => {
      if (this.busy && this.runId === run) this.backend.stop();
    }, STOP_GRACE_MS);
    try {
      await this.backend.call("stop", {});
    } catch {
      if (this.busy && this.runId === run) this.backend.stop();
    }
  }

  private async hint(text: string): Promise<void> {
    if (/^\/?(stop|dừng|dừng lại|huỷ|hủy)$/i.test(text.trim())) return this.cancel();
    try {
      const result = await this.backend.call("hint", { text });
      this.post({ type: "hintSent", hint: text, text: String((result as { text?: string }).text ?? "") });
    } catch (err) {
      this.post({ type: "error", message: (err as Error).message });
    }
  }

  async answer(text: string): Promise<void> {
    const question = this.question;
    if (this.busy || !question) return;
    if (question.kind === "approval" && /^(y|yes|có|ok)$/i.test(text.trim()) && question.changes && question.root) {
      const problems = await this.diff.problems(question.changes, question.root);
      if (problems.length) {
        const go = await vscode.window.showWarningMessage(
          `Khoan áp dụng: ${problems.join("; ")}. Agent sẽ từ chối ghi nếu file đã đổi.`,
          { modal: true }, "Vẫn áp dụng");
        if (go !== "Vẫn áp dụng") return;
      }
    }
    if (this.question !== question) return;                // answered elsewhere while the dialog was open
    this.question = undefined;
    if (question.kind === "approval") void this.diff.closeTabs();
    this.post({ type: "answered", text: approvalLabel(question, text) });
    await this.run("answer", { chat: this.chatId, text });
  }

  private async run(method: string, params: object): Promise<void> {
    this.busy = true;
    this.runId += 1;
    this.post({ type: "busy", value: true });
    try {
      await this.backend.request(method, params, (event) => this.onEvent(event));
    } catch (err) {
      this.post({ type: "error", message: (err as Error).message });
    } finally {
      this.busy = false;
      this.post({ type: "busy", value: false });
    }
  }

  private onEvent(event: HubEvent): void {
    if (event.type === "question") return this.onQuestion(event);
    if (event.type === "progress" || event.type === "draft" || event.type === "reply" || event.type === "error" || event.type === "dismissed"
      || event.type === "memory_offer") this.post(event);
  }

  private onQuestion(question: QuestionEvent): void {
    this.question = question;
    if (question.root) this.lastRoot = question.root;
    this.post(question);
    if (question.kind !== "approval" || !question.changes?.length || !question.root) return;
    void this.diff.show(question.changes, question.root);
    const n = question.changes.length;
    const what = question.new_project ? `tạo dự án mới (${n} file) tại ${question.root}` : `sửa ${n} file`;
    void vscode.window.showInformationMessage(`Agent Hub đề xuất ${what}. Xem diff rồi chọn:`, "Duyệt và ghi", "Huỷ")
      .then((choice) => {
        if (choice && this.question === question) void this.answer(choice === "Duyệt và ghi" ? "y" : "n");
      });
  }

  async showDiff(): Promise<void> {
    if (!(await this.diff.showLast())) void vscode.window.showInformationMessage("Không có diff nào đang chờ duyệt.");
  }

  async newChat(): Promise<void> {
    if (this.busy) {
      void vscode.window.showWarningMessage("Agent Hub đang chạy, đợi xong rồi mở cuộc trò chuyện mới.");
      return;
    }
    const old = this.chatId;
    await this.context.workspaceState.update(CHAT_KEY, randomUUID());
    this.question = undefined;
    void this.diff.closeTabs();
    this.post({ type: "clear" });
    try {
      await this.backend.call("reset", { chat: old });
    } catch {
      /* the old thread is only housekeeping */
    }
  }

  async askSelection(): Promise<void> {
    const text = await vscode.window.showInputBox({ prompt: "Hỏi Agent Hub về đoạn đang chọn",
      placeHolder: "vd: giải thích đoạn này · /code thêm kiểm tra lỗi cho hàm này" });
    if (!text) return;
    await vscode.commands.executeCommand(`${ChatView.id}.focus`);
    await this.send(text, true, true);
  }

  // ---------------------------------------------------------------- attachments and editor helpers
  private postActiveFile(): void {
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.document.uri.scheme !== "file") {
      if (!editor) return;                                  // focus moved to the chat: keep the last file
      this.post({ type: "activeFile", file: null });
      return;
    }
    const sel = editor.selection;
    const lines = sel.isEmpty ? undefined
      : sel.start.line === sel.end.line ? `${sel.start.line + 1}` : `${sel.start.line + 1}-${sel.end.line + 1}`;
    this.post({ type: "activeFile", file: { path: editor.document.uri.fsPath, name: path.basename(editor.document.uri.fsPath), lines } });
  }

  private async pickFiles(): Promise<void> {
    const picked = await vscode.window.showOpenDialog({
      canSelectMany: true, openLabel: "Đính kèm",
      defaultUri: vscode.workspace.workspaceFolders?.[0]?.uri,
      filters: { "Code, tài liệu, ảnh": ["*"] },
    });
    if (picked?.length) this.postAttached(picked.map((u) => u.fsPath));
  }

  private async listFiles(): Promise<void> {
    const uris = await vscode.workspace.findFiles("**/*", FILE_EXCLUDE, MAX_LISTED_FILES);
    const items = uris.map((u) => ({ path: u.fsPath, rel: vscode.workspace.asRelativePath(u, true) }))
      .sort((a, b) => a.rel.localeCompare(b.rel));
    this.post({ type: "files", items });
  }

  private async attachUris(raw: string[]): Promise<void> {
    const files: string[] = [];
    for (const value of raw) {
      try {
        const uri = vscode.Uri.parse(value.trim(), true);
        if (uri.scheme === "file") files.push(uri.fsPath);
      } catch {
        /* not a URI */
      }
    }
    if (files.length) this.postAttached(files);
  }

  private postAttached(paths: string[]): void {
    this.post({ type: "attached", files: paths.map((p) => ({ path: p, name: path.basename(p) })) });
  }

  /** Pasted screenshot -> PNG/JPEG file in the extension's storage, attached like any other file. */
  private async savePastedImage(dataUrl: string, mime: string): Promise<void> {
    const match = /^data:(image\/[a-z+.-]+);base64,(.+)$/i.exec(dataUrl);
    if (!match) return;
    const ext = { "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif" }[match[1] || mime] ?? "png";
    const dir = vscode.Uri.joinPath(this.context.globalStorageUri, "pasted");
    await vscode.workspace.fs.createDirectory(dir);
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    const file = vscode.Uri.joinPath(dir, `paste-${stamp}.${ext}`);
    await vscode.workspace.fs.writeFile(file, Buffer.from(match[2], "base64"));
    this.postAttached([file.fsPath]);
  }

  /** `src/x.py:12-20` from a reply -> open the file at that line (relative to the project or workspace). */
  private async openFile(ref: string): Promise<void> {
    const match = /^(.*?)(?::(\d+)(?:-(\d+))?)?$/.exec(ref.trim());
    const rel = match?.[1] ?? ref;
    const start = match?.[2] ? Number(match[2]) - 1 : undefined;
    const end = match?.[3] ? Number(match[3]) - 1 : start;
    const roots = [this.question?.root, this.lastRoot, ...(vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath)]
      .filter((r): r is string => !!r);
    let target: vscode.Uri | undefined;
    for (const root of path.isAbsolute(rel) ? [""] : roots) {
      const candidate = vscode.Uri.file(root ? path.join(root, rel) : rel);
      try {
        await vscode.workspace.fs.stat(candidate);
        target = candidate;
        break;
      } catch {
        /* try the next root */
      }
    }
    if (!target) {
      const found = await vscode.workspace.findFiles(`**/${rel.replace(/^\.?\//, "")}`, FILE_EXCLUDE, 1);
      target = found[0];
    }
    if (!target) {
      void vscode.window.showWarningMessage(`Không tìm thấy file ${rel}`);
      return;
    }
    const selection = start !== undefined ? new vscode.Range(start, 0, end ?? start, 0) : undefined;
    await vscode.window.showTextDocument(target, { selection, preview: true });
  }

  private async insert(text: string): Promise<void> {
    const editor = vscode.window.activeTextEditor ?? vscode.window.visibleTextEditors[0];
    if (!editor) {
      void vscode.window.showWarningMessage("Mở một file trong editor để chèn code.");
      return;
    }
    await editor.edit((edit) => edit.replace(editor.selection, text));
    await vscode.window.showTextDocument(editor.document, editor.viewColumn);
  }

  private html(webview: vscode.Webview, media: vscode.Uri): string {
    const nonce = randomBytes(16).toString("base64");
    const css = webview.asWebviewUri(vscode.Uri.joinPath(media, "chat.css"));
    const js = webview.asWebviewUri(vscode.Uri.joinPath(media, "chat.js"));
    return `<!DOCTYPE html>
<html lang="vi"><head><meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${webview.cspSource} data:; style-src ${webview.cspSource}; script-src 'nonce-${nonce}';">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="stylesheet" href="${css}"></head>
<body>
  <main id="log" aria-label="Cuộc trò chuyện"></main>
  <div id="said" class="unseen" role="status"></div>
  <div id="composer">
    <button id="down" title="Xuống cuối" aria-label="Xuống cuối" data-icon="down" hidden></button>
    <div id="suggest" role="listbox" aria-label="Gợi ý lệnh và file" hidden></div>
    <div id="chips"></div>
    <textarea id="input" rows="1" aria-label="Tin nhắn cho Agent Hub" aria-controls="suggest" aria-autocomplete="list" placeholder="Hỏi, hoặc /code để sửa code…"></textarea>
    <div class="toolbar">
      <button class="icon" id="attach" title="Đính kèm file (code, PDF, DOCX, ảnh)" aria-label="Đính kèm file" data-icon="attach"></button>
      <button class="icon" id="mention" title="Chọn file trong workspace" aria-label="Chọn file trong workspace">@</button>
      <button class="icon" id="slash" title="Lệnh và agent" aria-label="Lệnh và agent">/</button>
      <span class="spacer"></span>
      <span class="tip" id="tip">Enter gửi · Shift+Enter xuống dòng</span>
      <button id="send" class="empty" title="Gửi (Enter)" aria-label="Gửi (Enter)" data-icon="up"></button>
    </div>
  </div>
  <script nonce="${nonce}" src="${js}"></script>
</body></html>`;
  }

  dispose(): void {
    this.listeners.forEach((l) => l.dispose());
  }
}

function approvalLabel(question: QuestionEvent, text: string): string {
  const t = text.trim().toLowerCase();
  if (question.kind === "command") return /^(y|yes|có|ok)$/.test(t) ? "Cho phép chạy lệnh" : "Bỏ qua lệnh";
  if (question.kind === "tool") return /^(y|yes|có|ok)$/.test(t) ? "Cho phép dùng tool" : t === "a" ? "Luôn cho phép tool này" : "Bỏ qua tool";
  if (question.kind !== "approval") return text;
  if (/^(y|yes|có|ok)$/.test(t)) return "Đã duyệt bản sửa";
  if (/^diff/.test(t)) return text;
  return "Đã huỷ bản sửa";
}

function debounce(fn: () => void, ms: number): () => void {
  let timer: NodeJS.Timeout | undefined;
  return () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(fn, ms);
  };
}
