import numpy as np

from argus.stock.outlook import analogue, walk_forward


def test_constant_series_is_range_with_complete_probabilities():
    close = np.full(420, 100.0)
    result = analogue(close, 20)
    assert result is not None
    assert result["direction"] == "flat"
    assert result["sample_size"] == 60
    assert sum(item["probability"] for item in result["scenarios"]) == 1.0
    assert result["probability_positive"] == 0
    assert result["probability_negative"] == 0
    assert result["lower_return"] == result["median_return"] == result["upper_return"] == 0


def test_analogue_uses_only_matured_candidates_and_ordered_quantiles():
    rng = np.random.default_rng(42)
    returns = rng.normal(0.0005, 0.015, 760)
    close = 100 * np.exp(np.cumsum(returns))
    result = analogue(close, 20)
    assert result is not None
    assert result["sample_size"] == 60
    assert result["lower_return"] <= result["median_return"] <= result["upper_return"]
    assert 0 <= result["probability_positive"] <= 1
    assert 0 <= result["probability_negative"] <= 1
    assert abs(sum(item["probability"] for item in result["scenarios"]) - 1) < 1e-6


def test_insufficient_history_returns_no_outlook():
    assert analogue(np.linspace(50, 80, 100), 20) is None


def test_walk_forward_reports_real_test_count():
    close = 100 * np.exp(np.cumsum(np.random.default_rng(7).normal(0, 0.01, 620)))
    result = walk_forward(close, 20)
    assert result["test_n"] > 0
    assert 0 <= result["brier"] <= 1
    assert 0 <= result["directional_accuracy"] <= 1
    assert isinstance(result["passed"], bool)
