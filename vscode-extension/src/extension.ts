import * as vscode from "vscode";
import { Backend } from "./backend";
import { ChatView } from "./chatView";
import { DiffReview } from "./diff";
import { SettingsPanel } from "./settingsPanel";
import { applyTelegramAutostart, syncTelegramAutostart } from "./telegramSetting";

export function activate(context: vscode.ExtensionContext): void {
  const log = vscode.window.createOutputChannel("Agent Hub");
  const backend = new Backend(log);
  const diff = new DiffReview();
  const settings = new SettingsPanel(context, backend);
  const chat = new ChatView(context, backend, diff, () => settings.show());

  context.subscriptions.push(
    log,
    backend,
    diff,
    chat,
    settings,
    vscode.commands.registerCommand("agentHub.openSettings", (section?: string) => settings.show(section)),
    vscode.window.registerWebviewViewProvider(ChatView.id, chat, { webviewOptions: { retainContextWhenHidden: true } }),
    vscode.commands.registerCommand("agentHub.newChat", () => chat.newChat()),
    vscode.commands.registerCommand("agentHub.askSelection", () => chat.askSelection()),
    vscode.commands.registerCommand("agentHub.showDiff", () => chat.showDiff()),
    vscode.commands.registerCommand("agentHub.showLog", () => log.show()),
    vscode.commands.registerCommand("agentHub.restartBackend", () => {
      backend.restart();
      void vscode.window.showInformationMessage("Agent Hub: backend sẽ khởi động lại ở tin nhắn tiếp theo.");
    }),
    vscode.workspace.onDidChangeWorkspaceFolders(() => backend.restart()),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("agentHub.telegramAutostart")) {
        void applyTelegramAutostart(backend);
        return;                              // the bot runs apart from the backend: no restart needed
      }
      if (e.affectsConfiguration("agentHub")) backend.restart();
    }),
  );
  // Mirror the real state only when the backend already runs: opening VS Code must not start Python.
  setTimeout(() => { if (backend.running) void syncTelegramAutostart(backend); }, 4000);
}
