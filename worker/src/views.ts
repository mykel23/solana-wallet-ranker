/** Every screen the bot can show: text plus buttons. Plain functions, easy to test. */
import type { Button, Latest, Runner, Screen, WalletScore } from "./types";

export const BTN_TOP = "🏆 Top wallets";
export const BTN_STATUS = "📊 Last run";
export const BTN_RUNNERS = "🚀 Runners";
export const BTN_HELP = "❓ Help";

/** The menu that stays under the text box. Each button just sends its words. */
export const MENU_KEYBOARD = {
  keyboard: [[{ text: BTN_TOP }, { text: BTN_STATUS }], [{ text: BTN_RUNNERS }, { text: BTN_HELP }]],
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
    { text: "📊 Last run", callback_data: "status" },
    { text: "🚀 Runners", callback_data: "runners" },
  ];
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
  const wallets = latest?.top ?? [];
  if (!wallets.length) {
    let text =
      "🏆 <b>Top wallets</b>\n\nNo wallet has passed all the checks yet. That's normal at the start: " +
      "the list fills up as the ranker sees the same wallets win on more tokens.";
    if (latest?.finished_ts) text += `\n\nLast run: ${ago(latest.finished_ts, now)}.`;
    return { text, buttons: [navRow()] };
  }
  const lines = [`🏆 <b>Top ${wallets.length} wallets</b> (analysis only, no trading)\n`];
  const buttons: Button[][] = [];
  wallets.forEach((w, i) => {
    lines.push(
      `${i + 1}. <code>${esc(short(w.wallet))}</code>  score <b>${Math.round(w.score)}</b>\n` +
        `    ${w.closed_trades} trades · ${pct(w.win_rate)} wins · ${sol(w.pnl_sol)} · ` +
        `hit ${w.runner_hits} runner${w.runner_hits === 1 ? "" : "s"}`,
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
  const w: WalletScore | undefined = latest?.top?.find((x) => x.wallet === wallet);
  if (!w) {
    return {
      text: `I don't have a current score for <code>${esc(wallet)}</code>. It may have dropped out of the top list.`,
      buttons: [walletLinks(wallet), navRow()],
    };
  }
  const verdict = w.passed
    ? "✅ passes all checks"
    : "⚠️ " + w.flags.map((f) => FLAG_NAMES[f] ?? f).join(", ");
  const lines = [
    `👛 <b>Wallet</b> <code>${esc(wallet)}</code>`,
    verdict,
    "",
    `Score: <b>${Math.round(w.score)}</b>/100`,
    `Closed trades: ${w.closed_trades} (${w.wins} wins, ${pct(w.win_rate)})`,
    `Profit after fees: <b>${sol(w.pnl_sol)}</b>`,
    `Profit factor: ${w.profit_factor.toFixed(2)}  ·  Consistency: ${pct(w.consistency)}`,
    `Biggest win share: ${pct(w.top_win_share)}  ·  Avg size: ${w.avg_size_sol.toFixed(2)} SOL`,
    `Typical hold: ${duration(w.median_hold_s)}  ·  Runners bought early: ${w.runner_hits}`,
    `Last trade: ${ago(w.last_trade_ts, now)}`,
  ];
  const trades = (w.trades ?? []).slice(-5).reverse();
  if (trades.length) {
    lines.push("", "<b>Recent closed trades</b>");
    for (const t of trades) {
      lines.push(`• <code>${esc(short(t.mint))}</code> ${sol(t.pnl_sol)} (in ${t.sol_spent.toFixed(2)} SOL)`);
    }
  }
  return { text: lines.join("\n"), buttons: [walletLinks(wallet), [{ text: "‹ Back to top", callback_data: "top" }]] };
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
    `Wallets passing all checks: ${latest.passing}`,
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
      "• 🏆 Top wallets: the current best wallets. Tap one for its details.\n" +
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
