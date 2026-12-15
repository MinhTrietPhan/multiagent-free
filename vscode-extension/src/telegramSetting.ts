import * as vscode from "vscode";
import { Backend } from "./backend";

/** `agentHub.telegramAutostart` in VS Code Settings: a checkbox for "start the Telegram bot at login".
 * The real state lives in the OS (Run key, systemd, LaunchAgent) and can also change from the CLI
 * (`hub telegram autostart on|off`) or Agent Hub: Cài đặt, so the checkbox follows it when we learn it. */
let syncing = false;

export async function mirrorTelegramAutostart(actual: boolean): Promise<void> {
  const config = vscode.workspace.getConfiguration("agentHub");
  if (config.get<boolean>("telegramAutostart", false) === actual) return;
  syncing = true;
  try {
    await config.update("telegramAutostart", actual, vscode.ConfigurationTarget.Global);
  } finally {
    syncing = false;
  }
}

export async function syncTelegramAutostart(backend: Backend): Promise<void> {
  try {
    const result = (await backend.call("settings.telegram", { action: "state" })) as { telegram?: { autostart?: boolean } };
    await mirrorTelegramAutostart(!!result.telegram?.autostart);
  } catch {
    // backend not configured yet: leave the checkbox as it is
  }
}

export async function applyTelegramAutostart(backend: Backend): Promise<void> {
  if (syncing) return;
  const on = vscode.workspace.getConfiguration("agentHub").get<boolean>("telegramAutostart", false);
  try {
    const result = (await backend.call("settings.telegram", { action: "autostart", on })) as {
      message?: string; telegram?: { autostart?: boolean };
    };
    const lines = String(result.message ?? "").split("\n").filter(Boolean);
    const actual = !!result.telegram?.autostart;
    if (actual !== on || lines.some((l) => /^(❌|Chưa)/.test(l))) {
      void vscode.window.showErrorMessage("Agent Hub · Telegram: " + (lines.find((l) => /^(❌|Chưa|Tự bật)/.test(l)) ?? lines.join(" · ")));
      await mirrorTelegramAutostart(actual);
    } else {
      void vscode.window.showInformationMessage("Agent Hub · Telegram: " + lines.join(" · "));
    }
  } catch (err) {
    void vscode.window.showErrorMessage("Agent Hub · Telegram: " + (err as Error).message);
  }
}
