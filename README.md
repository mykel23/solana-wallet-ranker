# Solana wallet ranker (stage 1)

Finds Solana wallets that keep making money on meme coins and sends the best
ones to Telegram. **Analysis only: it never buys, sells, or touches a wallet key.**

## What it does

Every 6 hours GitHub runs the ranker:

1. **Find runners.** Solana tokens whose price ran up at least 100% in the last
   day, with real liquidity, from young pools (GeckoTerminal, free).
2. **Collect early buyers.** The first 50 wallets that bought each runner
   (Helius). Wallets that bought in the launch block, or created the token,
   are marked as insiders and never ranked.
3. **Score the wallets** on their own recent trading (last 200 transactions):
   number of closed trades, win rate, profit after fees, profit factor,
   consistency over time, and how many runners they caught early.
4. **Drop the ones not worth copying:** bots (more than 10 swaps a minute),
   insiders, one-hit wonders (one trade is most of the profit, or under 5
   trades), bait wallets (dump within 30 seconds), and wash traders (lots of
   break-even round trips, or buying and selling in the same block).
5. **Send the top 10 to Telegram.**

Wallets that show up across many runners rise over time, because the ranker
remembers 14 days of early-buyer sightings between runs.

## Telegram bot

The bot runs on Cloudflare Workers (free), like the planner bot, so buttons
answer instantly:

- 🏆 **Top wallets**: tap a wallet for its stats and recent trades.
- 📊 **Last run**: when the ranker ran and what it found.
- 🚀 **Runners**: the tokens studied, with DexScreener and GMGN links.
- **Solscan / GMGN / 📋 Copy** on every wallet.
- Paste any wallet address to see its score.

Only you can use it: the first chat to message the bot becomes its owner.

## Your buttons on GitHub (Actions tab)

| Workflow | What it does |
|---|---|
| **Send test alert** | Sends one test message to Telegram and checks your keys. |
| **Rank wallets** | Runs the ranker now (it also runs every 6 hours by itself). |
| **Deploy Telegram bot** | Puts the menu bot on Cloudflare. Runs by itself. |

## Secrets (GitHub → Settings → Secrets and variables → Actions)

| Name | What |
|---|---|
| `HELIUS` (or `HELIUS_API_KEY`) | Helius key (blockchain data) |
| `TELEGRAM_BOT` (or `TELEGRAM_BOT_TOKEN`) | Bot token from @BotFather |
| `TELEGRAM_CHAT_ID` | Optional. Found automatically from your first message to the bot. |
| `CLOUDFLARE_API_TOKEN` | Cloudflare token from the "Edit Cloudflare Workers" template |
| `CLOUDFLARE_ACCOUNT_ID` | Your Cloudflare account ID |

Keys live only there. They are never in the code, the logs, or chat.

## Costs

All free plans: Helius (1M credits a month; the ranker stops itself at 6,000
credits a run, about 720k a month at most), GeckoTerminal, Telegram,
Cloudflare Workers, and GitHub Actions.

## For developers

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q                       # Python tests
python -m ranker.run --dry-run            # needs HELIUS_API_KEY; prints instead of sending
cd worker && npm ci && npm run typecheck && npm test
```

All thresholds are in `ranker/config.py`. Results from every run are kept in
`state/rankings/` (Actions cache, not the repo) for the stage 2 paper-copy bot.
