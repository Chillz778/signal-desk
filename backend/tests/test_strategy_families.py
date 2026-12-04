"""Causal pivot behavior and active strategy registry checks."""

import unittest
from datetime import datetime, timedelta, timezone

from app.backtesting.models import StrategyContext
from app.domain.models import Candle
from app.strategies import STRATEGY_CLASSES, build_strategy
from app.strategies.structure import confirmed_pivots


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def candle(index: int, high: float, low: float) -> Candle:
    return Candle(START + timedelta(hours=4 * index), 100, high, low, 100, 1)


class StrategyFamilyTests(unittest.TestCase):
    def test_pivot_is_unavailable_until_all_right_bars_close(self) -> None:
        bars = [candle(i, 10, 5) for i in range(8)]
        bars[3] = candle(3, 12, 4)
        self.assertFalse(any(p.index == 3 for p in confirmed_pivots(bars[:5], 2, 2)))
        pivot = next(p for p in confirmed_pivots(bars[:6], 2, 2) if p.kind == "high")
        self.assertEqual(pivot.index, 3)
        self.assertEqual(pivot.confirmation_index, 5)

    def test_only_requested_strategy_families_are_active(self) -> None:
        self.assertEqual(set(STRATEGY_CLASSES), {"smc_swing", "support_resistance"})
        self.assertEqual(build_strategy("smc_swing").execution_timeframe, "4h")
        self.assertEqual(build_strategy("support_resistance").execution_timeframe, "4h")
        with self.assertRaises(ValueError):
            build_strategy("trend_following")

    def test_both_strategies_fail_closed_without_complete_context(self) -> None:
        context = StrategyContext(
            instrument="BTCUSD",
            as_of=START + timedelta(days=1),
            execution_timeframe="4h",
            bars_by_timeframe={"1day": (), "4h": ()},
        )
        for strategy in (build_strategy("smc_swing"), build_strategy("support_resistance")):
            with self.subTest(strategy=strategy.name):
                self.assertIsNone(strategy.evaluate(context))


if __name__ == "__main__":
    unittest.main()
