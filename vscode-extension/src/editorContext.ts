import * as vscode from "vscode";
import { Selection } from "./protocol";

export interface EditorContext {
  root?: string;
  file?: string;
  selection?: Selection;
}

/** Project root, open file and selected lines of the active editor (only real files on disk). */
export function editorContext(includeFile: boolean, forceSelection = false): EditorContext {
  const editor = vscode.window.activeTextEditor;
  const folders = vscode.workspace.workspaceFolders ?? [];
  if (!editor || editor.document.uri.scheme !== "file") {
    return { root: folders[0]?.uri.fsPath };
  }
  const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri) ?? folders[0];
  const ctx: EditorContext = { root: folder?.uri.fsPath };
  if (!includeFile && !forceSelection) return ctx;
  ctx.file = editor.document.uri.fsPath;
  const sel = editor.selection;
  if (!sel.isEmpty) {
    ctx.selection = {
      text: editor.document.getText(sel),
      start_line: sel.start.line + 1,
      end_line: sel.end.line + 1,
    };
  }
  return ctx;
}
