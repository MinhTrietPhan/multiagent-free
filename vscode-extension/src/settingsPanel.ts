import { randomBytes } from "crypto";
import * as vscode from "vscode";
import { Backend } from "./backend";
import { mirrorTelegramAutostart } from "./telegramSetting";

/** "Agent Hub · Cài đặt": an editor tab that reads and edits the hub's settings through the backend. */
export class SettingsPanel implements vscode.Disposable {
  private panel: vscode.WebviewPanel | undefined;
  private readonly listeners: vscode.Disposable[] = [];

  constructor(private readonly context: vscode.ExtensionContext, private readonly backend: Backend) {}

  show(section?: string): void {
    if (this.panel) {
      this.panel.reveal();
      if (section) void this.panel.webview.postMessage({ type: "section", section });
      return;
    }
    const media = vscode.Uri.joinPath(this.context.extensionUri, "media");
    const panel = vscode.window.createWebviewPanel("agentHub.settings", "Agent Hub · Cài đặt", vscode.ViewColumn.Active, {
      enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [media],
    });
    panel.iconPath = vscode.Uri.joinPath(media, "icon.svg");
    panel.webview.html = this.html(panel.webview, media, section);
    panel.webview.onDidReceiveMessage((msg) => void this.onMessage(msg), undefined, this.listeners);
    panel.onDidDispose(() => (this.panel = undefined), undefined, this.listeners);
    this.panel = panel;
  }

  private post(message: object): void {
    void this.panel?.webview.postMessage(message);
  }

  private async call(method: string, params: object = {}): Promise<Record<string, unknown>> {
    const result = (await this.backend.call(method, params)) as unknown as Record<string, unknown>;
    return result;
  }

  private async onMessage(msg: { type: string; [key: string]: unknown }): Promise<void> {
    const reqId = msg.reqId;
    try {
      switch (msg.type) {
        case "load": {
          const data = await this.call("settings.get");
          const telegram = data.telegram as { autostart?: boolean } | undefined;
          if (telegram) void mirrorTelegramAutostart(!!telegram.autostart);
          const config = vscode.workspace.getConfiguration("agentHub");
          this.post({
            type: "data", reqId, data,
            vscode: {
              pythonPath: config.get("pythonPath", ""), hubDir: config.get("hubDir", ""),
              extraWorkspaceRoots: config.get<string[]>("extraWorkspaceRoots", []),
              folders: (vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath),
            },
          });
          return;
        }
        case "call": {
          const method = String(msg.method);
          const result = await this.call(method, (msg.params as object) ?? {});
          this.post({ type: "result", reqId, result });
          const telegram = (result as { telegram?: { autostart?: boolean } }).telegram;
          if (method === "settings.telegram" && telegram) void mirrorTelegramAutostart(!!telegram.autostart);
          if (method === "settings.saveEnv" && (result as { restart?: boolean }).restart) {
            this.backend.restart();         // models/keys/privacy are read when the backend starts
          }
          return;
        }
        case "saveVscode": {
          const config = vscode.workspace.getConfiguration("agentHub");
          const values = msg.values as Record<string, unknown>;
          for (const key of ["pythonPath", "hubDir", "extraWorkspaceRoots"]) {
            if (key in values) await config.update(key, values[key], vscode.ConfigurationTarget.Global);
          }
          this.post({ type: "result", reqId, result: { ok: true } });
          return;
        }
        case "openFile": {
          const uri = vscode.Uri.file(String(msg.path));
          try {
            await vscode.workspace.fs.stat(uri);
          } catch {
            await vscode.workspace.fs.writeFile(uri, new Uint8Array());
          }
          await vscode.window.showTextDocument(uri, { preview: false });
          return;
        }
        case "reveal":
          await vscode.commands.executeCommand("revealFileInOS", vscode.Uri.file(String(msg.path)));
          return;
        case "openFolder":
          await vscode.commands.executeCommand("vscode.openFolder", vscode.Uri.file(String(msg.path)), { forceNewWindow: true });
          return;
        case "copy":
          await vscode.env.clipboard.writeText(String(msg.text ?? ""));
          void vscode.window.setStatusBarMessage("Đã chép", 2000);
          return;
        case "restart":
          this.backend.restart();
          void vscode.window.setStatusBarMessage("Agent Hub: backend sẽ khởi động lại", 3000);
          return;
        case "runInTerminal": {
          const terminal = vscode.window.createTerminal("Agent Hub");
          terminal.show();
          terminal.sendText(String(msg.command ?? ""), false);    // typed, not run: the user presses Enter
          return;
        }
        case "pickFolder": {
          const picked = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false });
          this.post({ type: "result", reqId, result: { path: picked?.[0]?.fsPath ?? "" } });
          return;
        }
        case "pickFile": {
          const picked = await vscode.window.showOpenDialog({ canSelectFolders: false, canSelectFiles: true, canSelectMany: false });
          this.post({ type: "result", reqId, result: { path: picked?.[0]?.fsPath ?? "" } });
          return;
        }
      }
    } catch (err) {
      this.post({ type: "result", reqId, error: (err as Error).message });
    }
  }

  private html(webview: vscode.Webview, media: vscode.Uri, section?: string): string {
    const nonce = randomBytes(16).toString("base64");
    const css = webview.asWebviewUri(vscode.Uri.joinPath(media, "settings.css"));
    const js = webview.asWebviewUri(vscode.Uri.joinPath(media, "settings.js"));
    return `<!DOCTYPE html>
<html lang="vi"><head><meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${webview.cspSource} data:; style-src ${webview.cspSource}; script-src 'nonce-${nonce}';">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link href="${css}" rel="stylesheet">
<title>Agent Hub · Cài đặt</title>
</head><body data-section="${section ?? ""}">
  <div id="app"><div class="loading">Đang tải cài đặt…</div></div>
  <script nonce="${nonce}" src="${js}"></script>
</body></html>`;
  }

  dispose(): void {
    this.panel?.dispose();
    this.listeners.forEach((l) => l.dispose());
  }
}
