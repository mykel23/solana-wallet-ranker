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
  steady: [],
  top: [
    {
      wallet: WALLET, score: 81.2, steady_score: 77, passed: true, steady: true, flags: [], closed_trades: 9,
      wins: 7, win_rate: 0.778, pnl_sol: 4.21, profit_factor: 3.4, top_win_share: 0.31, median_hold_s: 1800,
      avg_size_sol: 0.8, consistency: 1, active_days: 4, runner_hits: 2, last_trade_ts: 1_799_990_000,
      copy: { priced: 8, avg_return: 0.22, median_return: 0.1, win_rate: 0.625, own_avg_return: 0.41 },
      trades: [{ mint: "MintA", sol_spent: 1, pnl_sol: 1, closed_ts: 2, copy_return: 0.5 }],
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
    expect(screenFor(BTN_TOP, latest)).toMatchObject({ text: expect.stringContaining("copying: +22%/trade") });
    expect(screenFor("/steady", latest)).toMatchObject({ text: expect.stringContaining("No wallet has passed") });
    expect(screenFor("/backtest", latest)).toMatchObject({ text: expect.stringContaining("No backtest has run yet") });
    expect(screenFor("/status", latest)).toMatchObject({ text: expect.stringContaining("420") });
    expect(screenFor("/runners", latest)).toMatchObject({ text: expect.stringContaining("MEME") });
    expect(screenFor(WALLET, latest)).toMatchObject({ text: expect.stringContaining("Top score: <b>81</b>") });
    expect(screenFor(WALLET, latest)).toMatchObject({ text: expect.stringContaining("they made +41%") });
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

describe("backtest", () => {
  it("is stored and shown in plain words", async () => {
    const env = fakeEnv();
    const calls = mockTelegram();
    const bt = {
      finished_ts: 1_800_000_000, weeks: 3, delay_s: 5, sol_usd: 140, wallets_used: 12, trades: 85,
      hit_2x_pct: 9, near_zero_pct: 14, win_pct: 47, avg_return: 0.06,
      balances: [{ start_usd: 50, bet_usd: 5, end_usd: 61.2, weekly: [3, -2, 10.2], worst_week_usd: -2, best_week_usd: 10.2, fees_usd: 7.9 }],
      notes: ["Small bets lose a big share to fixed fees."],
    };
    await handleIngest(env, { kind: "backtest", data: bt as any, chat_id: 42 });
    const text = calls[0].body.text as string;
    expect(text).toContain("2x or more: 9%");
    expect(text).toContain("<b>Start $50</b> ($5 a trade) → $61");
    expect(text).toContain("worst week -$2");
    expect(screenFor("/backtest", latest, bt as any)).toMatchObject({ text: expect.stringContaining("85") });
  });
});

describe("plain message", () => {
  it("is passed straight to the owner", async () => {
    const env = fakeEnv();
    const calls = mockTelegram();
    await handleIngest(env, { kind: "message", data: { text: "🎯 <b>Paper sniper</b>" }, chat_id: 42 });
    expect(calls[0].body.text).toBe("🎯 <b>Paper sniper</b>");
    expect(calls[0].body.chat_id).toBe(42);
  });
});
