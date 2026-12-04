export interface Env {
  RANKER: KVNamespace;
  TELEGRAM_BOT_TOKEN: string;
  /** Only for tests. */
  TELEGRAM_API_BASE?: string;
}

export interface Trade {
  mint: string;
  sol_spent: number;
  pnl_sol: number;
  closed_ts: number;
  copy_return?: number | null;
}

export interface CopyCheck {
  priced: number;
  avg_return: number;
  median_return: number;
  win_rate: number;
  own_avg_return: number;
}

export interface WalletScore {
  wallet: string;
  score: number;
  steady_score: number;
  passed: boolean;
  steady: boolean;
  flags: string[];
  closed_trades: number;
  wins: number;
  win_rate: number;
  pnl_sol: number;
  profit_factor: number;
  top_win_share: number;
  median_hold_s: number;
  avg_size_sol: number;
  consistency: number;
  active_days: number;
  runner_hits: number;
  source?: string; // "runner", "solanatracker", "gmgn", or several joined with "+"
  copy: CopyCheck | null;
  last_trade_ts: number;
  trades: Trade[];
}

export interface Runner {
  mint: string;
  symbol: string;
  pool: string;
  price_change_pct: number;
  liquidity_usd: number;
  fdv_usd: number;
}

export interface Latest {
  finished_ts: number;
  runners: Runner[];
  wallets_analysed: number;
  wallets_tracked?: number;
  passing: number;
  steady_count?: number;
  copy_checked?: number;
  copy_pending?: number;
  credits_used: number;
  credit_budget: number;
  warnings: string[];
  top: WalletScore[];
  steady?: WalletScore[];
}

/** Results of the backtest workflow (ranker/backtest.py). */
export interface Backtest {
  finished_ts: number;
  weeks: number;
  delay_s: number;
  sol_usd: number;
  wallets_used: number;
  trades: number;
  hit_2x_pct: number;
  near_zero_pct: number;
  win_pct: number;
  avg_return: number;
  balances: { start_usd: number; bet_usd: number; end_usd: number; weekly: number[]; worst_week_usd: number; best_week_usd: number; fees_usd: number }[];
  notes: string[];
}

export interface Chat {
  id: number;
  type: string;
}

export interface TelegramUpdate {
  update_id: number;
  message?: { message_id: number; chat: Chat; text?: string };
  callback_query?: {
    id: string;
    data?: string;
    message?: { message_id: number; chat: Chat };
  };
}

export type Button = { text: string; callback_data: string } | { text: string; url: string } | { text: string; copy_text: { text: string } };

export interface Screen {
  text: string;
  buttons: Button[][];
}
