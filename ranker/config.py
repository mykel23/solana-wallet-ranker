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
MAX_CREDITS_PER_RUN = 6_000           # free plan: 1,000,000 a month

# How much history to read.
EARLY_TXS_PER_TOKEN = 200             # earliest swaps read for each runner pool
EARLY_BUYERS_PER_TOKEN = 50           # first N distinct buyers count as "early"
INSIDER_LAUNCH_SLOTS = 2              # buys this close to the first trade = insider/sniper
WALLET_TXS_TO_ANALYSE = 200           # recent transactions read per candidate wallet
MAX_WALLETS_ANALYSED_PER_RUN = 40
REANALYSE_AFTER_HOURS = 24            # reuse a wallet's score for this long
STATE_KEEP_DAYS = 14                  # forget early-buyer sightings older than this

# ------------------------------------------------------------------ scoring
MIN_CLOSED_TRADES = 5                 # fewer than this = not enough evidence
MIN_WIN_RATE = 0.50
CLOSED_IF_SOLD_FRACTION = 0.90        # position counts as closed once 90% is sold
ONE_HIT_MAX_SHARE = 0.60              # one win can't be more than 60% of all winnings
BOT_MAX_SWAPS_PER_MINUTE = 10         # more than this in any 60 seconds = bot
BAIT_MAX_MEDIAN_HOLD_SECONDS = 30     # dumping this fast, again and again = bait/bot
WASH_FLAT_PNL_FRACTION = 0.005        # round trip within 0.5% = "flat"
WASH_MAX_FLAT_SHARE = 0.30            # more than 30% flat round trips = wash trading
WASH_MAX_SAME_SLOT_ROUNDTRIPS = 3     # buy and sell in the same block

# ----------------------------------------------------------------- alerts
TOP_WALLETS_IN_ALERT = 10
