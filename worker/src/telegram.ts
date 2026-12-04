import type { Button, Env } from "./types";

function apiUrl(env: Env, method: string): string {
  const base = env.TELEGRAM_API_BASE || "https://api.telegram.org";
  return `${base}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`;
}

export async function call(env: Env, method: string, body: unknown): Promise<unknown> {
  const res = await fetch(apiUrl(env, method), {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = (await res.json().catch(() => null)) as { ok?: boolean; description?: string; result?: unknown } | null;
  if (!res.ok || !data?.ok) {
    throw new Error(`Telegram ${method} failed (${res.status}): ${data?.description ?? "no description"}`);
  }
  return data.result;
}

export type Markup = { inline_keyboard: Button[][] } | Record<string, unknown> | undefined;

export function inline(buttons: Button[][]): Markup {
  return buttons.length ? { inline_keyboard: buttons } : undefined;
}

export async function send(env: Env, chatId: number, text: string, markup?: Markup): Promise<void> {
  await call(env, "sendMessage", {
    chat_id: chatId,
    text,
    parse_mode: "HTML",
    link_preview_options: { is_disabled: true },
    ...(markup ? { reply_markup: markup } : {}),
  });
}

/** Redraw a message in place (button taps feel instant). Falls back to a new message. */
export async function edit(env: Env, chatId: number, messageId: number, text: string, markup?: Markup) {
  try {
    await call(env, "editMessageText", {
      chat_id: chatId,
      message_id: messageId,
      text,
      parse_mode: "HTML",
      link_preview_options: { is_disabled: true },
      ...(markup ? { reply_markup: markup } : {}),
    });
  } catch (err) {
    // "message is not modified" means it already shows this screen: nothing to do.
    if (String(err).includes("not modified")) return;
    await send(env, chatId, text, markup);
  }
}

export async function answerCallback(env: Env, id: string): Promise<void> {
  await call(env, "answerCallbackQuery", { callback_query_id: id }).catch(() => undefined);
}
