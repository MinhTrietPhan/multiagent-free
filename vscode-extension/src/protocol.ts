/** Messages of `hub-serve` (src/hub/interfaces/vscode/server.py). */
export interface Change {
  path: string;
  action: "create" | "modify";
  new_text: string;
  newline: string;
  orig_hash: string | null;
  added: number;
  removed: number;
}

export interface QuestionEvent {
  type: "question";
  kind: "approval" | "command" | "tool" | "folder" | "plan" | "agent_question" | "menu" | "choice" | "text";
  text: string;
  options?: { answer: string; label: string }[];
  changes?: Change[];
  root?: string | null;
  new_project?: boolean;
}

export type HubEvent =
  | { type: "ready"; version: number }
  | { type: "progress"; text: string }
  | { type: "draft"; text: string }              // the answer while it is written; "" takes it back
  | QuestionEvent
  | { type: "reply"; agent: string; text: string; cost: string; models: string[]; applied?: boolean }
  | { type: "error"; message: string }
  | { type: "dismissed"; text: string }
  | { type: "memory_offer"; id: string; text: string; scope: "user" | "project"; where: string }
  | { type: "result"; items?: { id: string; title: string; text: string; at: string }[]; text?: string;
      question?: QuestionEvent | null; history?: { role: string; content: string; agent?: string }[]; commands?: object[]; version?: number }
  | { type: "done" };

export interface Selection {
  text: string;
  start_line: number;
  end_line: number;
}
