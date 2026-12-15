import { ChildProcessWithoutNullStreams, execFile, spawn } from "child_process";
import * as readline from "readline";
import * as vscode from "vscode";
import { HubEvent } from "./protocol";

type Handler = (event: HubEvent) => void;

/** The `hub-serve` child process: one JSON request per line in, events per line out. */
export class Backend implements vscode.Disposable {
  private proc: ChildProcessWithoutNullStreams | undefined;
  private ready: Promise<void> | undefined;
  private nextId = 1;
  private handlers = new Map<number, { onEvent: Handler; resolve: () => void }>();

  constructor(private readonly log: vscode.OutputChannel) {}

  private start(): Promise<void> {
    const config = vscode.workspace.getConfiguration("agentHub");
    const python = config.get<string>("pythonPath") || "python";
    const folders = (vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath);
    const roots = [...folders, ...(config.get<string[]>("extraWorkspaceRoots") ?? [])];
    const cwd = config.get<string>("hubDir") || folders[0] || process.cwd();
    const env: NodeJS.ProcessEnv = { ...process.env, PYTHONUTF8: "1", NO_COLOR: "1", HUB_SPINNER: "false" };
    // The backend remembers these folders (shared with CLI/Telegram) on top of HUB_WORKSPACE_ROOTS from .env
    if (roots.length) env.HUB_VSCODE_FOLDERS = roots.join(";");

    this.log.appendLine(`[agent-hub] ${python} -m hub.interfaces.vscode.server (cwd ${cwd})`);
    const proc = spawn(python, ["-m", "hub.interfaces.vscode.server"], { cwd, env, windowsHide: true });
    this.proc = proc;
    proc.stderr.setEncoding("utf8");
    proc.stderr.on("data", (chunk: string) => this.log.append(chunk));

    return new Promise<void>((resolve, reject) => {
      let started = false;
      proc.on("error", (err) => {
        this.log.appendLine(`[agent-hub] không chạy được Python: ${err.message}`);
        if (!started) reject(new Error(`Không chạy được "${python}". Đặt agentHub.pythonPath tới Python đã cài agent-hub.`));
      });
      proc.on("exit", (code) => {
        this.log.appendLine(`[agent-hub] backend dừng (mã ${code})`);
        if (this.proc === proc) {            // unexpected exit (a stop/restart already failed its requests)
          this.proc = undefined;
          this.ready = undefined;
          this.failPending("Backend đã dừng. Xem log: Agent Hub: Mở log.");
        }
        if (!started) reject(new Error(`Backend dừng ngay khi khởi động (mã ${code}). Kiểm tra agentHub.pythonPath (Python phải cài agent-hub), rồi xem log: Agent Hub: Mở log.`));
      });
      const lines = readline.createInterface({ input: proc.stdout, crlfDelay: Infinity });
      lines.on("line", (line) => {
        let msg: HubEvent & { id?: number };
        try {
          msg = JSON.parse(line);
        } catch {
          this.log.appendLine(`[agent-hub] dòng không phải JSON: ${line}`);
          return;
        }
        if (msg.type === "ready") {
          started = true;
          resolve();
          return;
        }
        const handler = msg.id === undefined ? undefined : this.handlers.get(msg.id);
        if (!handler) {
          if (msg.type === "error") this.log.appendLine(`[agent-hub] ${msg.message}`);
          return;
        }
        if (msg.type === "done") {
          this.handlers.delete(msg.id!);
          handler.resolve();
        } else {
          handler.onEvent(msg);
        }
      });
    });
  }

  /** Send one request; `onEvent` gets every event until the server says `done`. */
  async request(method: string, params: object, onEvent: Handler): Promise<void> {
    if (!this.ready) this.ready = this.start();
    try {
      await this.ready;
    } catch (err) {
      this.ready = undefined;
      throw err;
    }
    const id = this.nextId++;
    return new Promise<void>((resolve) => {
      this.handlers.set(id, { onEvent, resolve });
      this.proc!.stdin.write(JSON.stringify({ id, method, params }) + "\n", "utf8");
    });
  }

  /** Collect the single `result` event of a quick request. */
  async call(method: string, params: object): Promise<Extract<HubEvent, { type: "result" }>> {
    let result: Extract<HubEvent, { type: "result" }> = { type: "result" };
    let error: string | undefined;
    await this.request(method, params, (e) => {
      if (e.type === "result") result = e;
      if (e.type === "error") error = e.message;
    });
    if (error) throw new Error(error);
    return result;
  }

  private failPending(message: string): void {
    const pending = [...this.handlers.values()];
    this.handlers.clear();
    for (const h of pending) {
      h.onEvent({ type: "error", message });
      h.resolve();
    }
  }

  /** Stop whatever is running: kill the backend and its children (git, pytest...); it restarts on the next message. */
  stop(): void {
    if (!this.proc) return;
    this.log.appendLine("[agent-hub] dừng theo yêu cầu");
    this.kill("Đã dừng. Phần agent đã làm xong trước đó (nếu có) vẫn được giữ.");
  }

  /** True while the Python backend process is up (nothing is started by asking). */
  get running(): boolean {
    return this.proc !== undefined;
  }

  restart(): void {
    this.kill("Backend đang khởi động lại, gửi lại tin nhắn.");
  }

  dispose(): void {
    this.kill("Extension đã tắt.");
  }

  private kill(message: string): void {
    const proc = this.proc;
    this.proc = undefined;
    this.ready = undefined;
    this.failPending(message);
    if (!proc) return;
    proc.stdin.end();
    if (process.platform === "win32" && proc.pid) {
      execFile("taskkill", ["/pid", String(proc.pid), "/T", "/F"], { windowsHide: true }, () => undefined);
    } else {
      proc.kill();
    }
  }
}
