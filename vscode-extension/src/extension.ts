import * as vscode from "vscode";
import { Backend } from "./backend";
import { ChatView } from "./chatView";
import { DiffReview } from "./diff";

export function activate(context: vscode.ExtensionContext): void {
  const log = vscode.window.createOutputChannel("Agent Hub");
  const backend = new Backend(log);
  const diff = new DiffReview();
  const chat = new ChatView(context, backend, diff);

  context.subscriptions.push(
    log,
    backend,
    diff,
    chat,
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
      if (e.affectsConfiguration("agentHub")) backend.restart();
    }),
  );
}

export function deactivate(): void {}
