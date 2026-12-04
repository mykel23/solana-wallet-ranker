from ranker import config
from ranker.copysim import copy_check, copy_return, price_after
from tests.helpers import tx

M = "MintX"


class FakeHelius:
    """Pool history: list of txs; transactions_after filters by time."""
    def __init__(self, history):
        self.history, self.calls = history, 0

    def transactions_after(self, address, ts, limit=10):
        self.calls += 1
        return [t for t in self.history.get(address, []) if t["blockTime"] >= ts][:limit]


def pool_tx(who, side, price, ts, tokens=1000):
    sol = price * tokens
    if side == "buy":
        return tx(who, M, 0, tokens, -sol, ts=ts, slot=ts)
    return tx(who, M, tokens, 0, sol, ts=ts, slot=ts)


def test_price_after_uses_others_after_delay():
    t0 = 1_700_000_000
    h = FakeHelius({"Pool111": [
        pool_tx("Target", "buy", 0.001, t0),
        pool_tx("Early", "buy", 0.0011, t0 + 2),                  # inside the delay: too soon
        pool_tx("Seller", "sell", 0.0012, t0 + 6),                 # wrong side
        pool_tx("Buyer", "buy", 0.0013, t0 + 7),
    ]})
    p = price_after(h, "Pool111", M, t0, "buy", exclude="Target")
    assert abs(p - 0.0013) < 1e-12


def test_price_after_gives_up_when_too_late():
    t0 = 1_700_000_000
    h = FakeHelius({"Pool111": [pool_tx("Late", "buy", 0.002, t0 + config.COPY_DELAY_SECONDS
                                        + config.COPY_MAX_PRICE_WAIT_SECONDS + 5)]})
    assert price_after(h, "Pool111", M, t0, "buy", exclude="Target") is None


def test_copy_return_costs():
    # price doubles: 2*(1-c)/(1+c) - 1, minus fixed fees on a 0.25 SOL bet
    c = config.COPY_SLIPPAGE + config.COPY_DEX_FEE
    r = copy_return(1.0, 2.0, 0.25)
    assert abs(r - (2 * (1 - c) / (1 + c) - 1 - 2 * config.COPY_FIXED_FEE_SOL / 0.25)) < 1e-9
    assert copy_return(1.0, 1.0, 0.25) < 0      # flat trade loses money once you copy it


def test_copy_check_end_to_end():
    t0 = 1_700_000_000
    h = FakeHelius({"Pool111": [
        pool_tx("A", "buy", 0.0012, t0 + 6),
        pool_tx("B", "sell", 0.0030, t0 + 906),
    ]})
    sc = {"wallet": "Target", "trades": [{"mint": M, "buy_vault": "Pool111", "sell_vault": "Pool111",
                                          "opened_ts": t0, "sell_ts": t0 + 900, "closed_ts": t0 + 900,
                                          "own_return": 1.8}]}
    res = copy_check(h, sc)
    assert res["priced"] == 1 and res["avg_return"] > 1.0
    assert sc["trades"][0]["copy_return"] == res["avg_return"]


def test_pool_price_ignores_trader_fees():
    from ranker.swaps import pool_price
    t = tx("Small", M, 0, 1000, -0.5)          # wallet paid 0.5 SOL incl. fees
    # make the wallet's own SOL change bigger (fees + rent): pool price must not change
    t["meta"]["postBalances"][0] -= int(0.003 * 1_000_000_000)
    side, price = pool_price(t, "Pool111", M)
    assert side == "buy" and abs(price - 0.0005) < 1e-12
