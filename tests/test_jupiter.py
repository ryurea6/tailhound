"""Regression tests for the exit-depth probe.

The bug these lock down: the probe used to size the sell as
`size_usd / SOL_PRICE * 1e9` base units of the *token* under test, i.e. it sold
~$1 of a token instead of $100. Thin tokens then looked safe.
"""
import pytest

from tailhound.jupiter import exit_probe_amount


def test_exit_probe_amount_uses_token_price_and_decimals():
    # $100 of a $0.00193 token with 6 decimals = 51,813.47 tokens
    amount = exit_probe_amount(100.0, 0.00193, 6)
    assert amount == 51_813_471_502
    assert amount / 10 ** 6 * 0.00193 == pytest.approx(99.999, rel=1e-4)


def test_exit_probe_amount_scales_with_decimals():
    assert exit_probe_amount(100.0, 1.0, 9) == 100 * 10 ** 9
    assert exit_probe_amount(100.0, 200.0, 6) == 500_000


def test_exit_probe_amount_rejects_bad_price():
    with pytest.raises(ValueError):
        exit_probe_amount(100.0, 0.0, 6)
    with pytest.raises(ValueError):
        exit_probe_amount(100.0, None, 6)  # type: ignore[arg-type]


def test_depth_refuses_to_guess_without_price():
    from tailhound.jupiter import Jupiter

    out = Jupiter().depth("So11111111111111111111111111111111111111112", size_usd=100)
    assert out["ok"] is False
    assert "price" in out["error"]
