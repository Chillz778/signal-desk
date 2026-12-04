"""Daily-bias SMC swing strategy: sweep, structure shift, displacement, FVG retest."""

from dataclasses import dataclass
from collections.abc import Sequence
import os

from app.backtesting.models import StrategyContext, TradeSetup
from app.domain.models import Candle
from app.indicators import atr
from app.strategies.structure import Pivot, confirmed_pivots, directional_structure


@dataclass(frozen=True, slots=True)
class FVG:
    direction: str
    lower: float
    upper: float
    formation_index: int
    formation_time: str


class SMCSwingStrategy:
    name = "smc_swing"
    version = "1.0.0"
    execution_timeframe = "4h"

    def __init__(self) -> None:
        self.pivot_left = int(os.getenv("SMC_PIVOT_LEFT", "3"))
        self.pivot_right = int(os.getenv("SMC_PIVOT_RIGHT", "3"))
        self.displacement_body_atr = float(os.getenv("SMC_DISPLACEMENT_BODY_ATR", "0.70"))
        self.displacement_range_atr = float(os.getenv("SMC_DISPLACEMENT_RANGE_ATR", "1.00"))
        self.equal_tolerance_atr = float(os.getenv("SMC_EQUAL_TOLERANCE_ATR", "0.10"))
        self.minimum_fvg_atr = float(os.getenv("SMC_MIN_FVG_ATR", "0.05"))
        self.sweep_buffer_atr = float(os.getenv("SMC_SWEEP_BUFFER_ATR", "0.0"))
        self.stop_buffer_atr = float(os.getenv("SMC_STOP_BUFFER_ATR", "0.10"))
        self.fvg_expiry_bars = int(os.getenv("SMC_FVG_EXPIRY_BARS", "8"))
        self.ob_lookback = int(os.getenv("SMC_OB_LOOKBACK", "5"))
        self.require_htf_bias = os.getenv("SMC_REQUIRE_HTF_BIAS", "true").lower() not in {"0", "false", "no"}
        self.require_ob = os.getenv("SMC_REQUIRE_ORDER_BLOCK", "false").lower() in {"1", "true", "yes"}

    def _fvg(self, bars: Sequence[Candle], index: int, atr_value: float) -> FVG | None:
        if index < 2:
            return None
        first, third = bars[index - 2], bars[index]
        if third.low > first.high and third.low - first.high >= self.minimum_fvg_atr * atr_value:
            return FVG("bullish", first.high, third.low, index, third.timestamp.isoformat())
        if third.high < first.low and first.low - third.high >= self.minimum_fvg_atr * atr_value:
            return FVG("bearish", third.high, first.low, index, third.timestamp.isoformat())
        return None

    @staticmethod
    def _displacement(candle: Candle, atr_value: float, side: str, body_min: float, range_min: float) -> bool:
        body = abs(candle.close - candle.open)
        span = candle.high - candle.low
        aligned = candle.close > candle.open if side == "bullish" else candle.close < candle.open
        return aligned and body >= body_min * atr_value and span >= range_min * atr_value

    def _scan_side(self, bars: Sequence[Candle], pivots: Sequence[Pivot], side: str) -> tuple[int, float, float, float, str, bool] | None:
        bullish = side == "bullish"
        direction = 1 if bullish else -1
        for sweep_i in range(2, len(bars) - 1):
            history_pivots = [p for p in pivots if p.confirmation_index < sweep_i and p.kind == ("low" if bullish else "high")]
            if not history_pivots:
                continue
            candle = bars[sweep_i]
            atr_value = atr(bars[:sweep_i + 1])
            if atr_value is None:
                continue
            levels = [p.price for p in history_pivots]
            # Equal-level pools are clustered with the same configurable ATR tolerance.
            level = levels[-1]
            for earlier in reversed(levels[:-1]):
                if abs(level - earlier) <= self.equal_tolerance_atr * atr_value:
                    level = (level + earlier) / 2
            penetration = self.sweep_buffer_atr * atr_value
            swept = candle.low < level - penetration and candle.close > level if bullish else candle.high > level + penetration and candle.close < level
            if not swept:
                continue
            sweep_extreme = candle.low if bullish else candle.high
            for break_i in range(sweep_i + 1, len(bars) - 1):
                break_bar = bars[break_i]
                known = [p for p in pivots if p.confirmation_index < break_i]
                opposing = [p for p in known if p.kind == ("high" if bullish else "low")]
                if not opposing:
                    continue
                broken = opposing[-1].price
                is_break = break_bar.close > broken if bullish else break_bar.close < broken
                previous_structure = directional_structure(known)
                structural_event = "CHoCH" if (previous_structure == ("bearish" if bullish else "bullish")) else "BOS"
                break_atr = atr(bars[:break_i + 1])
                if not is_break or break_atr is None or not self._displacement(break_bar, break_atr, side, self.displacement_body_atr, self.displacement_range_atr):
                    continue
                fvg = self._fvg(bars, break_i, break_atr)
                if fvg is None or fvg.direction != side:
                    continue
                block = next((bars[k] for k in range(break_i - 1, max(sweep_i, break_i - self.ob_lookback - 1), -1) if (bars[k].close < bars[k].open if bullish else bars[k].close > bars[k].open)), None)
                ob_present = block is not None and block.low <= fvg.upper and block.high >= fvg.lower
                if self.require_ob and not ob_present:
                    continue
                expiry = min(len(bars) - 1, fvg.formation_index + self.fvg_expiry_bars)
                for retest_i in range(fvg.formation_index + 1, expiry + 1):
                    retest = bars[retest_i]
                    touched = retest.low <= fvg.upper and retest.high >= fvg.lower
                    if not touched:
                        continue
                    midpoint = (fvg.lower + fvg.upper) / 2
                    confirmation = retest.close > retest.open and retest.close >= midpoint if bullish else retest.close < retest.open and retest.close <= midpoint
                    if not confirmation:
                        continue
                    targets = [p.price for p in opposing if ((p.price > retest.close) if bullish else (p.price < retest.close))]
                    if not targets:
                        continue
                    target = min(targets) if bullish else max(targets)
                    return retest_i, sweep_extreme, target, level, structural_event, ob_present
        return None

    def evaluate(self, context: StrategyContext) -> TradeSetup | None:
        bars = context.bars_by_timeframe.get("4h", ())
        daily = context.bars_by_timeframe.get("1day", ())
        if len(bars) < 40 or len(daily) < 20:
            return None
        daily_pivots = confirmed_pivots(daily, self.pivot_left, self.pivot_right)
        bias = directional_structure(daily_pivots)
        if self.require_htf_bias and bias == "neutral":
            return None
        pivots = confirmed_pivots(bars, self.pivot_left, self.pivot_right)
        current_atr = atr(bars)
        if current_atr is None:
            return None
        for side in ("bullish", "bearish"):
            if self.require_htf_bias and bias != side:
                continue
            result = self._scan_side(bars, pivots, side)
            if result is None or result[0] != len(bars) - 1:
                continue
            _, sweep, target, swept_level, structural_event, ob_present = result
            recent_ob = "Order Block overlap present" if ob_present else "No Order Block overlap (optional)"
            stop = sweep - self.stop_buffer_atr * current_atr if side == "bullish" else sweep + self.stop_buffer_atr * current_atr
            return TradeSetup(
                side="long" if side == "bullish" else "short",
                stop_loss=stop,
                targets=(target,),
                confirmations=("HTF structure bias: " + bias, "Liquidity sweep and reclaim: " + str(swept_level), f"Post-sweep {structural_event}, displacement and structure break confirmed", "Valid FVG retest and closed confirmation candle", recent_ob),
                invalidation_conditions=("Sweep extreme breached", "Setup expires after configured 4H bars"),
                higher_timeframe_bias=bias,
                entry_buffer_atr=0.0,
                valid_for_bars=1,
            )
        return None

    def monitor(self, context: StrategyContext) -> dict | None:
        """Return an informational watch state near an unconsumed 4H liquidity level."""
        bars = context.bars_by_timeframe.get("4h", ())
        daily = context.bars_by_timeframe.get("1day", ())
        if len(bars) < 20 or len(daily) < 20:
            return None
        volatility = atr(bars)
        if volatility is None:
            return None
        bias = directional_structure(confirmed_pivots(daily, self.pivot_left, self.pivot_right))
        pivots = confirmed_pivots(bars, self.pivot_left, self.pivot_right)
        lows = [p for p in pivots if p.kind == "low"]
        highs = [p for p in pivots if p.kind == "high"]
        candidates = [(p.price, "sell-side liquidity") for p in lows] if bias != "bearish" else [(p.price, "buy-side liquidity") for p in highs]
        if not candidates:
            return None
        close = context.bars_by_timeframe.get("5min", ())
        price = close[-1].close if close else bars[-1].close
        level, label = min(candidates, key=lambda item: abs(item[0] - price))
        distance = abs(level - price) / volatility
        if distance > float(os.getenv("ACTIVE_MONITOR_APPROACH_ATR", "0.35")):
            return None
        return {"state": "WATCHING", "trigger": f"Approaching {label}", "level": level, "distance_atr": distance, "bias": bias, "timeframe": "4h"}
