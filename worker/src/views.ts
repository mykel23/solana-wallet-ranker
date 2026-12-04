/** Every screen the bot can show: text plus buttons. Plain functions, easy to test. */
import type { Backtest, Button, Latest, Runner, Screen, WalletScore } from "./types";

export const BTN_TOP = "🏆 Top wallets";
export const BTN_STEADY = "🧘 Steady traders";
export const BTN_BACKTEST = "🧪 Backtest";
export const BTN_STATUS = "📊 Last run";
export const BTN_RUNNERS = "🚀 Runners";
export const BTN_HELP = "❓ Help";

/** The menu that stays under the text box. Each button just sends its words. */
export const MENU_KEYBOARD = {
  keyboard: [
    [{ text: BTN_TOP }, { text: BTN_STEADY }],
    [{ text: BTN_STATUS }, { text: BTN_RUNNERS }],
    [{ text: BTN_BACKTEST }, { text: BTN_HELP }],
  ],
  resize_keyboard: true,
  is_persistent: true,
};

const FLAG_NAMES: Record<string, string> = {
  bot: "trades like a bot",
  insider: "insider / launch sniper",
  too_few_trades: "too few trades",
  one_hit_wonder: "one lucky hit",
  bait_or_flipper: "dumps within seconds",
  wash: "wash trading",
  not_profitable: "not profitable",
  low_win_rate: "low win rate",
  airdrop_funded: "profits from free tokens",
  copy_pending: "copy check not done yet",
  copy_unprofitable: "copying them loses money",
  small_profit: "small total profit",
  small_bets: "small bets",
};

export function esc(s: unknown): string {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

export function short(addr: string): string {
  return addr.length > 10 ? `${addr.slice(0, 4)}…${addr.slice(-4)}` : addr;
}

export function ago(ts: number | undefined, now = Date.now() / 1000): string {
  if (!ts) return "never";
  const s = Math.floor(now - ts);
  if (s < 3600) return `${Math.max(1, Math.floor(s / 60))} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

const sol = (x: number) => `${x >= 0 ? "+" : ""}${x.toFixed(2)} SOL`;
const pct = (x: number) => `${Math.round(x * 100)}%`;

function duration(seconds: number): string {
  const s = Math.floor(seconds);
  if (s < 120) return `${s}s`;
  if (s < 7200) return `${Math.floor(s / 60)} min`;
  if (s < 172800) return `${Math.floor(s / 3600)} h`;
  return `${Math.floor(s / 86400)} d`;
}

export function navRow(): Button[] {
  return [
    { text: "🏆 Top", callback_data: "top" },
    { text: "🧘 Steady", callback_data: "steady" },
    { text: "📊 Run", callback_data: "status" },
    { text: "🧪 Test", callback_data: "bt" },
  ];
}

const pctSigned = (x: number) => `${x >= 0 ? "+" : ""}${Math.round(x * 100)}%`;

function copyLine(w: WalletScore): string {
  const c = w.copy;
  if (!c || !c.priced) return "copy check pending";
  return `copying: ${pctSigned(c.avg_return)}/trade`;
}

export function walletLinks(wallet: string): Button[] {
  return [
    { text: "Solscan", url: `https://solscan.io/account/${wallet}` },
    { text: "GMGN", url: `https://gmgn.ai/sol/address/${wallet}` },
    { text: "📋 Copy", copy_text: { text: wallet } },
  ];
}

export function welcomeScreen(): Screen {
  return {
    text:
      "👋 <b>Your Solana wallet ranker is connected.</b>\n\n" +
      "Every 6 hours I look for tokens that ran up big, find the wallets that bought early, " +
      "and send you the ones that keep winning. Analysis only: nothing is ever bought or sold.\n\n" +
      "Use the menu buttons below the text box any time. They answer right away.",
    buttons: [navRow()],
  };
}

export function topScreen(latest: Latest | null, now?: number): Screen {
  return listScreen("top", latest, now);
}

export function steadyScreen(latest: Latest | null, now?: number): Screen {
  return listScreen("steady", latest, now);
}

function listScreen(kind: "top" | "steady", latest: Latest | null, now?: number): Screen {
  const wallets = (kind === "top" ? latest?.top : latest?.steady) ?? [];
  const title = kind === "top" ? "🏆 <b>Top wallets</b>" : "🧘 <b>Steady traders</b>";
  const blurb =
    kind === "top"
      ? "Ranked by what <i>you</i> would have made copying them 5 seconds late, after fees, plus real profit."
      : "High win rate, profitable day after day, many trades, and still profitable to copy. Bets may be small.";
  if (!wallets.length) {
    let text = `${title}\n\nNo wallet has passed all the checks yet. That's normal at the start: each run adds more wallets and copy checks.`;
    if (latest?.copy_pending) text += `\n\n${latest.copy_pending} promising wallets are waiting for their copy check.`;
    if (latest?.finished_ts) text += `\nLast run: ${ago(latest.finished_ts, now)}.`;
    return { text, buttons: [navRow()] };
  }
  const lines = [`${title} (analysis only, no trading)`, blurb, ""];
  const buttons: Button[][] = [];
  wallets.forEach((w, i) => {
    const score = kind === "top" ? w.score : w.steady_score;
    lines.push(
      `${i + 1}. <code>${esc(short(w.wallet))}</code>  score <b>${Math.round(score)}</b>\n` +
        `    ${copyLine(w)} · ${w.closed_trades} trades · ${pct(w.win_rate)} wins · ${sol(w.pnl_sol)}` +
        ` · ${w.active_days}d`,
    );
    buttons.push([
      { text: `${i + 1}. ${short(w.wallet)} ›`, callback_data: `w:${w.wallet}` },
      { text: "Solscan", url: `https://solscan.io/account/${w.wallet}` },
      { text: "GMGN", url: `https://gmgn.ai/sol/address/${w.wallet}` },
    ]);
  });
  if (latest?.finished_ts) lines.push(`\nUpdated ${ago(latest.finished_ts, now)}. Tap a wallet for details.`);
  buttons.push(navRow());
  return { text: lines.join("\n"), buttons };
}

export function walletScreen(latest: Latest | null, wallet: string, now?: number): Screen {
  const w: WalletScore | undefined =
    latest?.top?.find((x) => x.wallet === wallet) ?? latest?.steady?.find((x) => x.wallet === wallet);
  if (!w) {
    return {
      text: `I don't have a current score for <code>${esc(wallet)}</code>. It may have dropped out of the top list.`,
      buttons: [walletLinks(wallet), navRow()],
    };
  }
  const lists = [w.passed ? "🏆 Top wallets" : "", w.steady ? "🧘 Steady traders" : ""].filter(Boolean).join(" + ");
  const verdict = lists
    ? `✅ on ${lists}` + (w.flags.length ? ` (note: ${w.flags.map((f) => FLAG_NAMES[f] ?? f).join(", ")})` : "")
    : "⚠️ " + w.flags.map((f) => FLAG_NAMES[f] ?? f).join(", ");
  const c = w.copy;
  const copyText =
    c && c.priced
      ? `If you'd copied ${c.priced} recent trades 5s late: <b>${pctSigned(c.avg_return)}</b> a trade on average ` +
        `(they made ${pctSigned(c.own_avg_return)}), ${pct(c.win_rate)} of copies won`
      : "Copy check: not done yet";
  const lines = [
    `👛 <b>Wallet</b> <code>${esc(wallet)}</code>`,
    verdict,
    "",
    `Top score: <b>${Math.round(w.score)}</b>/100 · Steady score: <b>${Math.round(w.steady_score)}</b>/100`,
    copyText,
    `Closed trades: ${w.closed_trades} (${w.wins} wins, ${pct(w.win_rate)})`,
    `Profit after fees: <b>${sol(w.pnl_sol)}</b>`,
    `Profit factor: ${w.profit_factor.toFixed(2)}  ·  Profitable days: ${pct(w.consistency)} of ${w.active_days}`,
    `Biggest win share: ${pct(w.top_win_share)}  ·  Avg size: ${w.avg_size_sol.toFixed(2)} SOL`,
    `Typical hold: ${duration(w.median_hold_s)}  ·  Runners bought early: ${w.runner_hits}`,
    `Last trade: ${ago(w.last_trade_ts, now)}`,
  ];
  if (w.source && w.source !== "runner") lines.push(`Found via: ${sourceName(w.source)}`);
  const trades = (w.trades ?? []).slice(-5).reverse();
  if (trades.length) {
    lines.push("", "<b>Recent closed trades</b>");
    for (const t of trades) {
      const cp = typeof t.copy_return === "number" ? ` · copy ${pctSigned(t.copy_return)}` : "";
      lines.push(`• <code>${esc(short(t.mint))}</code> ${sol(t.pnl_sol)} (in ${t.sol_spent.toFixed(2)} SOL)${cp}`);
    }
  }
  return { text: lines.join("\n"), buttons: [walletLinks(wallet), [{ text: "‹ Back to top", callback_data: "top" }]] };
}

const SOURCE_NAMES: Record<string, string> = {
  runner: "bought a runner early",
  solanatracker: "Solana Tracker top traders",
  gmgn: "GMGN smart money",
};

export function sourceName(source: string): string {
  return source.split("+").map((s) => SOURCE_NAMES[s] ?? s).join(" + ");
}

export function statusScreen(latest: Latest | null, now?: number): Screen {
  if (!latest?.finished_ts) {
    return { text: "📊 The ranker hasn't finished a run yet. The first one runs within 6 hours.", buttons: [navRow()] };
  }
  const lines = [
    "📊 <b>Last ranker run</b>",
    `Finished ${ago(latest.finished_ts, now)}`,
    `Runner tokens checked: ${latest.runners?.length ?? 0}`,
    `Wallets scored this run: ${latest.wallets_analysed}`,
    `Copy checks this run: ${latest.copy_checked ?? 0} (${latest.copy_pending ?? 0} waiting)`,
    `Top wallets: ${latest.passing} · Steady traders: ${latest.steady_count ?? 0}`,
    `Helius credits used: ${latest.credits_used.toLocaleString("en-US")} of ${latest.credit_budget.toLocaleString("en-US")} budget`,
  ];
  if (latest.warnings?.length) lines.push("", "⚠️ " + esc(latest.warnings.slice(0, 3).join("; ")));
  return { text: lines.join("\n"), buttons: [navRow()] };
}

export function runnersScreen(latest: Latest | null): Screen {
  const runners: Runner[] = latest?.runners ?? [];
  if (!runners.length) return { text: "🚀 No runner tokens in the last run.", buttons: [navRow()] };
  const lines = ["🚀 <b>Tokens that ran up</b> (from the last run)\n"];
  const buttons: Button[][] = [];
  runners.slice(0, 10).forEach((r, i) => {
    lines.push(
      `${i + 1}. <b>${esc(r.symbol)}</b> +${Math.round(r.price_change_pct)}% · liq $${Math.round(r.liquidity_usd / 1000)}k · ` +
        `mcap $${Math.round(r.fdv_usd / 1000)}k`,
    );
    buttons.push([
      { text: `${i + 1}. ${r.symbol}`.slice(0, 30), url: `https://dexscreener.com/solana/${r.pool || r.mint}` },
      { text: "GMGN", url: `https://gmgn.ai/sol/token/${r.mint}` },
    ]);
  });
  buttons.push(navRow());
  return { text: lines.join("\n"), buttons };
}

export function helpScreen(): Screen {
  return {
    text:
      "❓ <b>Solana wallet ranker</b>\n\n" +
      "Every 6 hours I find Solana tokens that ran up big, collect the wallets that bought them early, " +
      "and score those wallets on their own trading: win rate, profit after fees, consistency and number of trades. " +
      "I drop insiders, bots, one-hit wonders, bait wallets and wash traders.\n\n" +
      "This is analysis only. Nothing is bought or sold.\n\n" +
      "<b>Buttons</b>\n" +
      "• 🏆 Top wallets: ranked by what you'd have made copying them 5 seconds late, after fees.\n" +
      "• 🧘 Steady traders: consistent winners, day after day, even with small bets.\n" +
      "• 🧪 Backtest: how copying the picks would have done over past weeks.\n" +
      "• 📊 Last run: when the ranker last ran and what it found.\n" +
      "• 🚀 Runners: the tokens it studied.\n" +
      "• Solscan / GMGN open a wallet or token. 📋 Copy copies the address.\n\n" +
      "You can also paste a wallet address to see its score.",
    buttons: [navRow()],
  };
}

export function testScreen(checks: Record<string, boolean>, ts: number): Screen {
  const stamp = new Date(ts * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC";
  const lines = [
    "✅ <b>Test alert from your Solana wallet ranker</b>",
    "",
    "GitHub reached your Cloudflare bot, and the bot reached you.",
    `Sent ${stamp}.`,
  ];
  for (const [k, ok] of Object.entries(checks ?? {})) lines.push(`${ok ? "✅" : "❌"} ${esc(k)}`);
  return { text: lines.join("\n"), buttons: [navRow()] };
}

const usd = (x: number) => `${x < 0 ? "-" : ""}$${Math.abs(x).toLocaleString("en-US", { maximumFractionDigits: x !== 0 && Math.abs(x) < 10 ? 2 : 0 })}`;

export function backtestScreen(bt: Backtest | null, now?: number): Screen {
  if (!bt) {
    return {
      text: "🧪 <b>Backtest</b>\n\nNo backtest has run yet. It runs once a week by itself, or from GitHub: Actions → Backtest → Run workflow.",
      buttons: [navRow()],
    };
  }
  const lines = [
    "🧪 <b>Backtest</b> (past results, not a promise)",
    `Copying the ranker's picks over the last ${bt.weeks} weeks, buying ${bt.delay_s}s after them, with fees and slippage. ` +
      `Wallets were picked only from data before each week.`,
    "",
    `Copied trades: ${bt.trades} from ${bt.wallets_used} wallets`,
    `Won: ${Math.round(bt.win_pct)}% · 2x or more: ${Math.round(bt.hit_2x_pct)}% · went to ~zero: ${Math.round(bt.near_zero_pct)}%`,
    `Average copied trade: ${pctSigned(bt.avg_return)}`,
    "",
  ];
  for (const b of bt.balances) {
    const weeklyAvg = b.weekly.length ? b.weekly.reduce((a, x) => a + x, 0) / b.weekly.length : 0;
    lines.push(
      `<b>Start ${usd(b.start_usd)}</b> (${usd(b.bet_usd)} a trade) → ${usd(b.end_usd)}\n` +
        `    avg week ${usd(weeklyAvg)} · worst week ${usd(b.worst_week_usd)} · best ${usd(b.best_week_usd)} · fees ${usd(b.fees_usd)}`,
    );
  }
  if (bt.notes?.length) lines.push("", ...bt.notes.map((n) => `• ${esc(n)}`));
  lines.push("", `Ran ${ago(bt.finished_ts, now)}. SOL priced at ${usd(bt.sol_usd)}.`);
  return { text: lines.join("\n"), buttons: [navRow()] };
}
