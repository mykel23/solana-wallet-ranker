import { call, answerCallback, edit, inline, send } from "./telegram";
import type { Backtest, Env, Latest, Screen, TelegramUpdate } from "./types";
import {
  BTN_BACKTEST,
  BTN_HELP,
  BTN_RUNNERS,
  BTN_STATUS,
  BTN_STEADY,
  BTN_TOP,
  MENU_KEYBOARD,
  backtestScreen,
  helpScreen,
  runnersScreen,
  statusScreen,
  steadyScreen,
  testScreen,
  topScreen,
  walletScreen,
  welcomeScreen,
} from "./views";

const WALLET_RE = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;

export async function getOwner(env: Env): Promise<number | null> {
  const v = await env.RANKER.get("owner");
  return v ? Number(v) : null;
}

export async function setOwner(env: Env, chatId: number): Promise<void> {
  await env.RANKER.put("owner", String(chatId));
}

export async function getLatest(env: Env): Promise<Latest | null> {
  return (await env.RANKER.get("latest", "json")) as Latest | null;
}

export async function getBacktest(env: Env): Promise<Backtest | null> {
  return (await env.RANKER.get("backtest", "json")) as Backtest | null;
}

/** Pick the screen for a typed message or a menu button. */
export function screenFor(text: string, latest: Latest | null, bt: Backtest | null = null): Screen | "welcome" {
  const t = text.trim();
  const cmd = t.toLowerCase().split(/[\s@]/)[0];
  if (cmd === "/start" || cmd === "/menu") return "welcome";
  if (t === BTN_TOP || cmd === "/top" || cmd === "top") return topScreen(latest);
  if (t === BTN_STEADY || cmd === "/steady" || cmd === "steady") return steadyScreen(latest);
  if (t === BTN_BACKTEST || cmd === "/backtest" || cmd === "backtest") return backtestScreen(bt);
  if (t === BTN_STATUS || cmd === "/status" || cmd === "status") return statusScreen(latest);
  if (t === BTN_RUNNERS || cmd === "/runners" || cmd === "runners") return runnersScreen(latest);
  if (WALLET_RE.test(t)) return walletScreen(latest, t);
  return helpScreen();
}

export function screenForCallback(data: string, latest: Latest | null, bt: Backtest | null = null): Screen {
  if (data === "top") return topScreen(latest);
  if (data === "steady") return steadyScreen(latest);
  if (data === "bt") return backtestScreen(bt);
  if (data === "status") return statusScreen(latest);
  if (data === "runners") return runnersScreen(latest);
  if (data.startsWith("w:")) return walletScreen(latest, data.slice(2));
  return helpScreen();
}

async function sendWelcome(env: Env, chatId: number): Promise<void> {
  const w = welcomeScreen();
  await send(env, chatId, w.text, MENU_KEYBOARD); // menu under the text box
}

export async function handleUpdate(env: Env, update: TelegramUpdate): Promise<void> {
  const owner = await getOwner(env);

  if (update.callback_query) {
    const cq = update.callback_query;
    const msg = cq.message;
    await answerCallback(env, cq.id);
    if (!msg || msg.chat.id !== owner) return;
    const screen = screenForCallback(cq.data ?? "", await getLatest(env), await getBacktest(env));
    await edit(env, msg.chat.id, msg.message_id, screen.text, inline(screen.buttons));
    return;
  }

  const msg = update.message;
  if (!msg || msg.chat.type !== "private") return;
  if (owner === null) {
    // The first person to message the bot becomes its owner; everyone else is ignored.
    await setOwner(env, msg.chat.id);
    await sendWelcome(env, msg.chat.id);
    return;
  }
  if (msg.chat.id !== owner) {
    await send(env, msg.chat.id, "This is a private bot.");
    return;
  }
  const screen = screenFor(msg.text ?? "", await getLatest(env), await getBacktest(env));
  if (screen === "welcome") return sendWelcome(env, msg.chat.id);
  await send(env, msg.chat.id, screen.text, inline(screen.buttons));
}

export interface IngestBody {
  kind: "ranking" | "test" | "hello" | "backtest" | "message";
  data?: Record<string, unknown>;
  chat_id?: number | string | null;
}

/** Results and test messages from GitHub. */
export async function handleIngest(env: Env, body: IngestBody): Promise<{ sent: boolean; reason?: string }> {
  let owner = await getOwner(env);
  if (owner === null && body.chat_id) {
    owner = Number(body.chat_id);
    await setOwner(env, owner);
  }
  if (body.kind === "ranking" && body.data) {
    await env.RANKER.put("latest", JSON.stringify(body.data));
  }
  if (body.kind === "backtest" && body.data) {
    await env.RANKER.put("backtest", JSON.stringify(body.data));
  }
  if (owner === null) return { sent: false, reason: "no chat yet: send the bot any message in Telegram" };

  if (body.kind === "hello") {
    await sendWelcome(env, owner);
  } else if (body.kind === "test") {
    const d = (body.data ?? {}) as { checks?: Record<string, boolean>; ts?: number };
    const s = testScreen(d.checks ?? {}, d.ts ?? Date.now() / 1000);
    await send(env, owner, s.text, inline(s.buttons));
  } else if (body.kind === "backtest") {
    const s = backtestScreen(body.data as unknown as Backtest);
    await send(env, owner, s.text, inline(s.buttons));
  } else if (body.kind === "message") {
    const text = String((body.data as { text?: unknown } | undefined)?.text ?? "").slice(0, 4000);
    if (text) await send(env, owner, text);
  } else if (body.kind === "ranking") {
    const s = topScreen(body.data as unknown as Latest);
    await send(env, owner, s.text, inline(s.buttons));
  }
  return { sent: true };
}

export async function setCommands(env: Env): Promise<void> {
  await call(env, "setMyCommands", {
    commands: [
      { command: "top", description: "Top wallets by copy profit" },
      { command: "steady", description: "Steady, consistent traders" },
      { command: "backtest", description: "How copying would have done" },
      { command: "status", description: "Last ranker run" },
      { command: "runners", description: "Tokens that ran up" },
      { command: "menu", description: "Show the menu buttons" },
      { command: "help", description: "What this bot does" },
    ],
  });
}
