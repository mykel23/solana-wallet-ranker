from ranker.swaps import parse_swap
from tests.helpers import tx

W, M = "Wallet1111", "Mint1111"


def test_buy():
    s = parse_swap(tx(W, M, 0, 1000, -0.5))
    assert s.side == "buy" and s.wallet == W and s.mint == M
    assert s.vault == "Pool111"          # the pool's token account, used to price copies
    assert s.tokens == 1000 and abs(s.sol - 0.5) < 1e-9


def test_sell_includes_fees_in_sol():
    s = parse_swap(tx(W, M, 1000, 0, 0.795))
    assert s.side == "sell" and abs(s.sol - 0.795) < 1e-9


def test_wrapped_sol_counts_as_sol():
    s = parse_swap(tx(W, M, 0, 500, -0.001, wsol_change=-1.0))
    assert s.side == "buy" and abs(s.sol - 1.001) < 1e-9


def test_failed_tx_ignored():
    assert parse_swap(tx(W, M, 0, 1000, -0.5, err={"x": 1})) is None


def test_free_tokens_are_transfer_in():
    s = parse_swap(tx(W, M, 0, 1000, -0.000005))
    assert s.side == "transfer_in"


def test_other_wallet_in_same_tx():
    t = tx(W, M, 0, 1000, -0.5, extra_keys=("Other",))
    assert parse_swap(t, wallet="Other") is None


def test_mint_filter():
    assert parse_swap(tx(W, M, 0, 1000, -0.5), mint="SomethingElse") is None


def test_helius_key_from_pasted_url():
    from ranker.helius import clean_key
    assert clean_key(" abc-123 ") == "abc-123"
    assert clean_key("https://mainnet.helius-rpc.com/?api-key=abc-123") == "abc-123"
