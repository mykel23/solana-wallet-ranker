import { afterEach, describe, expect, it, vi } from "vitest";
import { getLatest, getOwner, handleIngest, handleUpdate, screenFor } from "../src/bot";
import worker from "../src/index";
import { derivedSecret } from "../src/auth";
import type { Latest } from "../src/types";
import { BTN_TOP } from "../src/views";
import { fakeEnv, mockTelegram } from "./fakes";

const WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU";
const latest: Latest = {
  finished_ts: 1_800_000_000,
  runners: [{ mint: "MintA", symbol: "MEME", pool: "PoolA", price_change_pct: 300, liquidity_usd: 50000, fdv_usd: 900000 }],
  wallets_analysed: 3,
  passing: 1,
  credits_used: 420,
  credit_budget: 6000,
  warnings: [],
  top: [
    {
      wallet: WALLET, score: 81.2, passed: true, flags: [], closed_trades: 9, wins: 7, win_rate: 0.778,
      pnl_sol: 4.21, profit_factor: 3.4, top_win_share: 0.31, median_hold_s: 1800, avg_size_sol: 0.8,
      consistency: 1, runner_hits: 2, last_trade_ts: 1_799_990_000,
      trades: [{ mint: "MintA", sol_spent: 1, sol_received: 2, pnl_sol: 1, opened_ts: 1, closed_ts: 2 }],
    },
  ],
};

const msg = (chatId: number, text: string) => ({
  update_id: 1,
  message: { message_id: 5, chat: { id: chatId, type: "private" }, text },
});

afterEach(() => vi.unstubAllGlobals());

describe("owner", () => {
  it("first person to write becomes the owner and gets the menu", async () => {
    const env = fakeEnv();
    const calls = mockTelegram();
    await handleUpdate(env, msg(42, "hi"));
    expect(await getOwner(env)).toBe(42);
    expect(calls[0].method).toBe("sendMessage");
    expect(calls[0].body.reply_markup.keyboard[0][0].text).toBe(BTN_TOP);
  });

  it("strangers are turned away", async () => {
    const env = fakeEnv();
    const calls = mockTelegram();
    await handleUpdate(env, msg(42, "hi"));
    await handleUpdate(env, msg(666, "/top"));
    expect(calls.at(-1)!.body.text).toBe("This is a private bot.");
    expect(await getOwner(env)).toBe(42);
  });

  it("GitHub can introduce the owner's chat", async () => {
    const env = fakeEnv();
    const calls = mockTelegram();
    const r = await handleIngest(env, { kind: "hello", chat_id: "77" });
    expect(r.sent).toBe(true);
    expect(await getOwner(env)).toBe(77);
    expect(calls[0].body.chat_id).toBe(77);
  });
});

describe("screens", () => {
  it("menu buttons and commands", () => {
    expect(screenFor(BTN_TOP, latest)).toMatchObject({ text: expect.stringContaining("Top 1 wallets") });
    expect(screenFor("/status", latest)).toMatchObject({ text: expect.stringContaining("420") });
    expect(screenFor("/runners", latest)).toMatchObject({ text: expect.stringContaining("MEME") });
    expect(screenFor(WALLET, latest)).toMatchObject({ text: expect.stringContaining("Score: <b>81</b>") });
    expect(screenFor("/start", latest)).toBe("welcome");
    expect(screenFor("what?", latest)).toMatchObject({ text: expect.stringContaining("Buttons") });
  });

  it("wallet button redraws the message in place", async () => {
    const env = fakeEnv();
    const calls = mockTelegram();
    await handleIngest(env, { kind: "ranking", data: latest as any, chat_id: 42 });
    expect(calls[0].body.reply_markup.inline_keyboard[0][0].callback_data).toBe(`w:${WALLET}`);
    await handleUpdate(env, {
      update_id: 2,
      callback_query: { id: "q", data: `w:${WALLET}`, message: { message_id: 9, chat: { id: 42, type: "private" } } },
    });
    const editCall = calls.find((c) => c.method === "editMessageText")!;
    expect(editCall.body.message_id).toBe(9);
    expect(editCall.body.text).toContain("Profit after fees");
    expect(calls.some((c) => c.method === "answerCallbackQuery")).toBe(true);
  });

  it("all callback_data fits Telegram's 64-byte limit", async () => {
    const env = fakeEnv();
    const calls = mockTelegram();
    await handleIngest(env, { kind: "ranking", data: latest as any, chat_id: 42 });
    for (const row of calls[0].body.reply_markup.inline_keyboard) {
      for (const b of row) if (b.callback_data) expect(new TextEncoder().encode(b.callback_data).length).toBeLessThanOrEqual(64);
    }
  });
});

describe("http", () => {
  const ctx = { waitUntil: (p: Promise<unknown>) => p, passThroughOnException() {} } as unknown as ExecutionContext;

  it("rejects ingest without the right key", async () => {
    const env = fakeEnv();
    const res = await worker.fetch(new Request("https://x/ingest", { method: "POST", body: "{}" }), env, ctx);
    expect(res.status).toBe(403);
  });

  it("stores rankings sent with the right key", async () => {
    const env = fakeEnv();
    mockTelegram();
    const res = await worker.fetch(
      new Request("https://x/ingest", {
        method: "POST",
        headers: { "X-Ranker-Auth": await derivedSecret("123:abc", "ranker-ingest") },
        body: JSON.stringify({ kind: "ranking", data: latest, chat_id: 42 }),
      }),
      env,
      ctx,
    );
    expect(res.status).toBe(200);
    expect((await getLatest(env))?.passing).toBe(1);
  });

  it("rejects fake Telegram calls", async () => {
    const env = fakeEnv();
    const res = await worker.fetch(new Request("https://x/telegram", { method: "POST", body: "{}" }), env, ctx);
    expect(res.status).toBe(403);
  });
});
