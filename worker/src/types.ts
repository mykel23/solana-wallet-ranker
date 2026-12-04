export interface Env {
  RANKER: KVNamespace;
  TELEGRAM_BOT_TOKEN: string;
  /** Only for tests. */
  TELEGRAM_API_BASE?: string;
}

export interface Trade {
  mint: string;
  sol_spent: number;
  sol_received: number;
  pnl_sol: number;
  opened_ts: number;
  closed_ts: number;
}

export interface WalletScore {
  wallet: string;
  score: number;
  passed: boolean;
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
  runner_hits: number;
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
  credits_used: number;
  credit_budget: number;
  warnings: string[];
  top: WalletScore[];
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
