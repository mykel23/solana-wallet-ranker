import { vi } from "vitest";
import type { Env } from "../src/types";

export function fakeKV(): KVNamespace {
  const store = new Map<string, string>();
  return {
    async get(key: string, type?: string) {
      const v = store.get(key);
      if (v === undefined) return null;
      return type === "json" ? JSON.parse(v) : v;
    },
    async put(key: string, value: string) {
      store.set(key, value);
    },
  } as unknown as KVNamespace;
}

export function fakeEnv(): Env {
  return { RANKER: fakeKV(), TELEGRAM_BOT_TOKEN: "123:abc", TELEGRAM_API_BASE: "https://tg.test" };
}

/** Capture Telegram API calls. */
export function mockTelegram() {
  const calls: { method: string; body: any }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const method = String(url).split("/").pop()!;
      calls.push({ method, body: JSON.parse(String(init.body)) });
      return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
    }),
  );
  return calls;
}
