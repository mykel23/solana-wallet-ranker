"""All tunable settings in one place.

Change a number here, commit, and the next run uses it. Nothing in this file is
secret: keys come only from GitHub Actions secrets (environment variables).
"""

# ---------------------------------------------------------------- discovery
# Where runner tokens come from: GeckoTerminal's free, keyless API.
GECKO_BASE = "https://api.geckoterminal.com/api/v2"
GECKO_TRENDING_PAGES = 3          # 20 pools per page
GECKO_DURATIONS = ("24h", "6h")   # trending windows to scan
GECKO_SECONDS_BETWEEN_CALLS = 7   # keyless limit is about 10 calls a minute

# A token counts as a "runner" when its main pool meets all of these.
RUNNER_MIN_PRICE_CHANGE_PCT = 100     # price up at least this much in 24h (or 6h)
RUNNER_MIN_LIQUIDITY_USD = 15_000     # filters out dust pools
RUNNER_MIN_FDV_USD = 100_000
RUNNER_MAX_POOL_AGE_HOURS = 72        # young pools, so "early" is reachable
MAX_RUNNER_TOKENS_PER_RUN = 10

# ------------------------------------------------------------------ helius
HELIUS_RPC = "https://mainnet.helius-rpc.com/"
HELIUS_REQUESTS_PER_SECOND = 8        # free plan allows 10
MAX_CREDITS_PER_RUN = 6_500           # free plan: 1,000,000 a month (4 runs a day = ~780k max)

# How much history to read.
EARLY_TXS_PER_TOKEN = 200             # earliest swaps read for each runner pool
EARLY_BUYERS_PER_TOKEN = 50           # first N distinct buyers count as "early"
INSIDER_LAUNCH_SLOTS = 2              # buys this close to the first trade = insider/sniper
WALLET_TXS_TO_ANALYSE = 400           # recent transactions read per candidate wallet
MAX_WALLETS_ANALYSED_PER_RUN = 100
REANALYSE_AFTER_HOURS = 24            # reuse a wallet's score for this long
STATE_KEEP_DAYS = 14                  # forget early-buyer sightings older than this

# ------------------------------------------------------------- seed lists
# Extra wallets suggested by public top-trader lists (ranker/seeds.py). Used
# only when SOLANATRACKER_API_KEY and/or GMGN_API_KEY are saved as secrets.
# Seeded wallets get exactly the same checks as every other wallet.
SEED_WALLETS_PER_RUN = 20             # seeded wallets scored per run (~40 credits each)
SEED_REFRESH_HOURS = 24               # fetch the lists once a day (Solana Tracker free: 2,500 calls/month)
SEED_KEEP_DAYS = 7                    # drop a suggestion no list has repeated for this long
SEED_DAYS = 30                        # Solana Tracker leaderboard window (1, 7, 30 or 90)
SEED_PER_LIST = 100
SEED_MIN_TRADES = 30                  # skip lucky streaks
SEED_MIN_ACTIVE_DAYS = 10             # traded on at least 10 of the 30 days
SEED_MAX_SINGLE_TOKEN_PCT = 30        # no more than 30% of profit from one coin
SEED_MIN_WIN_RATE_PCT = 50

# ------------------------------------------------------------------ scoring
MIN_CLOSED_TRADES = 5                 # fewer than this = not enough evidence
MIN_WIN_RATE = 0.50
CLOSED_IF_SOLD_FRACTION = 0.90        # position counts as closed once 90% is sold
ONE_HIT_MAX_SHARE = 0.60              # one win can't be more than 60% of all winnings
BOT_MAX_SWAPS_PER_MINUTE = 10         # more than this in any 60 seconds = bot
BOT_MAX_SWAPS_PER_DAY = 150           # or more than this a day on average = bot
AIRDROP_MAX_FREE_TOKENS = 3           # tokens sent for free from this many coins = insider/airdrop farmer
BAIT_MAX_MEDIAN_HOLD_SECONDS = 30     # dumping this fast, again and again = bait/bot
WASH_FLAT_PNL_FRACTION = 0.005        # round trip within 0.5% = "flat"
WASH_MAX_FLAT_SHARE = 0.30            # more than 30% flat round trips = wash trading
WASH_MAX_SAME_SLOT_ROUNDTRIPS = 3     # buy and sell in the same block

# Top-wallets list: real money, real bets.
MIN_PROFIT_SOL = 2.0                  # made at least this much (after fees) in the window read
MIN_AVG_SIZE_SOL = 0.2                # typical bet at least this big

# Steady-traders list: consistent winners, any bet size.
STEADY_MIN_TRADES = 10
STEADY_MIN_WIN_RATE = 0.60
STEADY_MIN_CONSISTENCY = 0.66         # profitable on at least 2 of every 3 days

# -------------------------------------------------------------- copy check
# "Copy profit": price each trade as if you bought COPY_DELAY_SECONDS after the
# wallet bought, and sold the same delay after it sold, paying real costs.
COPY_DELAY_SECONDS = 5
COPY_TRADES_CHECKED = 10              # most recent closed trades priced per wallet
COPY_WALLETS_PER_RUN = 15             # how many wallets get the check each run (~200 credits each)
COPY_MIN_PRICED_TRADES = 5            # need at least this many priced trades to judge
COPY_MIN_AVG_RETURN = 0.03            # copying must average at least +3% a trade, after costs
COPY_SLIPPAGE = 0.01                  # extra 1% worse price each side (you're one more buyer/seller)
COPY_DEX_FEE = 0.01                   # DEX / launchpad trading fee, each side (pump.fun ~1%, AMMs 0.25-1%)
COPY_FIXED_FEE_SOL = 0.0012           # per swap: network + priority fee + tip, paid in and out
COPY_CHECK_BET_SOL = 0.25             # bet size used for the copy check's fee maths
COPY_MAX_PRICE_WAIT_SECONDS = 600     # no trade within 10 min after the delay = can't price it

# ----------------------------------------------------------------- alerts
TOP_WALLETS_IN_ALERT = 10

# ---------------------------------------------------------------- backtest
# Walk-forward: for each test week, pick wallets using only their trades from
# the days before it, then copy their trades during that week.
# Run by hand (Actions -> Backtest). Everything fetched is cached, so a re-run
# only pays for new data.
BACKTEST_WEEKS = 13                   # about 3 months
BACKTEST_LOOKBACK_DAYS = 5           # most early buyers are wallets only days old
BACKTEST_WALLET_POOL = 150            # discovered wallets considered
BACKTEST_BOT_SKIP_DAYS = 2            # 1,000+ transactions inside this many days = bot: don't fetch
BACKTEST_TXS_PER_WALLET = 3000       # up to ~300 credits per wallet
BACKTEST_PICKS_PER_WEEK = 8           # wallets copied each week
BACKTEST_MAX_TRADES_PER_WALLET_WEEK = 10
BACKTEST_MAX_CREDITS = 15_000         # per run (~1.5% of the free month); stops cleanly if reached
BACKTEST_STRICT = False               # True: picks must pass every ranker check (none did on 2026-12-04)
BACKTEST_START_BALANCES_USD = (50, 100, 500, 2000, 5000)
BACKTEST_BET_FRACTION = 0.10          # each copy uses 10% of the current balance...
BACKTEST_MIN_BET_USD = 5              # ...but at least $5
BACKTEST_IMPACT_PER_USD = 1 / 20_000  # bigger bets move thin meme pools: +0.5% worse price per $100
BACKTEST_MAX_IMPACT = 0.10
