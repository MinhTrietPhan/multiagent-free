import { createHash } from "crypto";
import * as vscode from "vscode";
import { Change } from "./protocol";

export const SCHEME = "agent-hub-proposed";

/** Shows the Code Agent's proposed files in VS Code's own diff editor (read-only right side). */
export class DiffReview implements vscode.TextDocumentContentProvider, vscode.Disposable {
  private readonly contents = new Map<string, string>();
  private readonly changed = new vscode.EventEmitter<vscode.Uri>();
  readonly onDidChange = this.changed.event;
  private readonly registration = vscode.workspace.registerTextDocumentContentProvider(SCHEME, this);
  private last: { changes: Change[]; root: string } | undefined;
  private round = 0;

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.contents.get(uri.toString()) ?? "";
  }

  private proposedUri(change: Change, side: "new" | "empty"): vscode.Uri {
    return vscode.Uri.from({ scheme: SCHEME, path: "/" + change.path, query: `${side}-${this.round}` });
  }

  /** Open one diff tab per file: left = file on disk (empty for a new file), right = proposed text. */
  async show(changes: Change[], root: string): Promise<void> {
    this.round += 1;
    this.contents.clear();
    this.last = { changes, root };
    for (const [index, change] of changes.entries()) {
      const right = this.proposedUri(change, "new");
      const text = change.newline === "\r\n" ? change.new_text.replace(/\n/g, "\r\n") : change.new_text;
      this.contents.set(right.toString(), text);
      let left = vscode.Uri.joinPath(vscode.Uri.file(root), change.path);
      if (change.action === "create") {
        left = this.proposedUri(change, "empty");
        this.contents.set(left.toString(), "");
      }
      const label = change.action === "create" ? "file mới" : `+${change.added} −${change.removed}`;
      await vscode.commands.executeCommand("vscode.diff", left, right,
        `${change.path} ↔ Agent Hub đề xuất (${label})`,
        { preview: false, preserveFocus: index > 0 });
    }
  }

  async showLast(): Promise<boolean> {
    if (!this.last) return false;
    await this.show(this.last.changes, this.last.root);
    return true;
  }

  /** Reasons approving now would go wrong: unsaved edits, or the file changed since the agent read it. */
  async problems(changes: Change[], root: string): Promise<string[]> {
    const found: string[] = [];
    for (const change of changes) {
      const uri = vscode.Uri.joinPath(vscode.Uri.file(root), change.path);
      const open = vscode.workspace.textDocuments.find((d) => d.uri.fsPath.toLowerCase() === uri.fsPath.toLowerCase());
      if (open?.isDirty) found.push(`${change.path} có thay đổi chưa lưu`);
      if (change.action === "modify" && change.orig_hash) {
        try {
          const bytes = await vscode.workspace.fs.readFile(uri);
          if (createHash("sha256").update(bytes).digest("hex") !== change.orig_hash) {
            found.push(`${change.path} đã đổi từ lúc agent đọc`);
          }
        } catch {
          found.push(`${change.path} không còn trên đĩa`);
        }
      }
    }
    return found;
  }

  /** Close the diff tabs this review opened. */
  async closeTabs(): Promise<void> {
    this.last = undefined;
    const tabs = vscode.window.tabGroups.all.flatMap((g) => g.tabs).filter((tab) => {
      const input = tab.input;
      return input instanceof vscode.TabInputTextDiff && input.modified.scheme === SCHEME;
    });
    if (tabs.length) await vscode.window.tabGroups.close(tabs);
  }

  dispose(): void {
    this.registration.dispose();
    this.changed.dispose();
  }
}
