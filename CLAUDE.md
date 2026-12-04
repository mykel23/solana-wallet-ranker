# CLAUDE.md

Plan of record: Google Drive "Claude Shared/trading/crypto/solana-wallet-ranker/README.md".
Shared-Drive rules: "Claude Shared/00-START-HERE-SYSTEM.md" (log changes as new
files in updates/, never edit existing files through the connector, never store
secrets there).

## Ground rules
- Stage 1 is analysis only. No trading code, no private keys, no signing. Ever.
- Paper mode (stage 2) comes before any real money. Turning on live trading
  (stage 3) is Marcus's switch alone; code must never enable it by itself.
- Secrets only as GitHub Actions secrets (Marcus saved them as HELIUS and TELEGRAM_BOT;
  workflows also accept HELIUS_API_KEY / TELEGRAM_BOT_TOKEN,
  TELEGRAM_CHAT_ID optional, CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID) or
  Cloudflare secrets. Never ask Marcus to paste a key in chat. Never print one.
- Marcus isn't a developer: keep any steps for him short, plain, and few.
- Every crypto trade is a US taxable event: when trading starts (stage 2 paper,
  stage 3 live), log every trade with date, price and fees from day one.

## Stages
1. Wallet ranker (this repo): runners -> early buyers -> score -> Telegram.
2. Paper copy: copy every passing wallet on paper with a few seconds' delay and
   all fees; drop wallets that don't hold up. Reads `state/rankings/*.json`
   (each wallet's closed trades are included). Needs an always-on host.
3. Live copy: only wallets profitable in paper mode for ~2 weeks; burner wallet;
   max size per trade, max open positions, daily loss limit; take profit, stop
   loss, time limit.

## Layout
- `ranker/` Python. `run.py` is the pipeline; `config.py` holds every threshold.
  `swaps.py` turns any DEX transaction into buy/sell from balance changes (fees
  included). `scoring.py` metrics and filters. `notify.py` sends results to the
  Cloudflare bot, or straight to Telegram if the bot isn't connected.
- `worker/` Cloudflare Worker (TypeScript) that owns the Telegram webhook, keeps
  the latest ranking in KV, and answers buttons instantly.
- GitHub <-> Worker auth: HMAC-SHA256 of the bot token ("ranker-ingest",
  "telegram-webhook"), so no extra secret. The ranker finds the Worker's URL
  from Telegram's getWebhookInfo.
- State (`state/`) lives in the GitHub Actions cache, never in git.

## Data sources and budgets
- GeckoTerminal keyless API: ~10 calls/min.
- Optional seed lists (`seeds.py`): Solana Tracker top-traders leaderboard
  (secret SOLANATRACKER_API_KEY or SOLANATRACKER; free plan 2,500 calls/month)
  and GMGN smart money/KOL trades (GMGN_API_KEY or GMGN). Fetched once a day;
  up to SEED_WALLETS_PER_RUN seeded wallets are scored per run with the same checks.
- Helius free plan: 1M credits/month, 10 RPC req/s. Prefer
  getTransactionsForAddress (10 credits per 100 txs); falls back to
  getSignaturesForAddress + getTransaction (1 credit each). MAX_CREDITS_PER_RUN caps a run.
- GitHub Actions on a private repo: 2,000 free minutes/month. Don't add frequent schedules.
