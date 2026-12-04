"""Independent horizontal-zone support/resistance swing setups."""

from dataclasses import dataclass
from collections.abc import Sequence
from datetime import datetime
import os

from app.backtesting.models import StrategyContext, TradeSetup
from app.domain.models import Candle
from app.indicators import atr
from app.strategies.structure import confirmed_pivots


@dataclass(frozen=True, slots=True)
class Zone:
    kind: str
    lower: float
    upper: float
    touches: int
    score: float
    last_index: int
    broken: bool = False
    role_reversal: str | None = None
    first_timestamp: str = ""
    last_timestamp: str = ""


class SupportResistanceStrategy:
    name = "support_resistance"
    version = "1.0.0"
    execution_timeframe = "4h"

    def __init__(self) -> None:
        self.left = int(os.getenv("SR_PIVOT_LEFT", "3"))
        self.right = int(os.getenv("SR_PIVOT_RIGHT", "3"))
        self.minimum_touches = int(os.getenv("SR_MIN_INTERACTIONS", "2"))
        self.minimum_score = float(os.getenv("SR_MIN_ZONE_STRENGTH", "35"))
        self.minimum_touch_separation = int(os.getenv("SR_MIN_TOUCH_SEPARATION_DAYS", "3"))
        self.maximum_zone_age_days = int(os.getenv("SR_MAX_ZONE_AGE_DAYS", "365"))
        self.zone_atr = float(os.getenv("SR_ZONE_TOLERANCE_ATR", "0.15"))
        self.buffer_atr = float(os.getenv("SR_BUFFER_ATR", "0.10"))
        self.expiry = int(os.getenv("SR_RETEST_EXPIRY_BARS", "8"))
        self.enable_support_rejection = os.getenv("SR_ENABLE_SUPPORT_REJECTION", "true").lower() not in {"0", "false", "no"}
        self.enable_resistance_rejection = os.getenv("SR_ENABLE_RESISTANCE_REJECTION", "true").lower() not in {"0", "false", "no"}
        self.enable_bull_breakout = os.getenv("SR_ENABLE_BULL_BREAKOUT_RETEST", "true").lower() not in {"0", "false", "no"}
        self.enable_bear_breakdown = os.getenv("SR_ENABLE_BEAR_BREAKDOWN_RETEST", "true").lower() not in {"0", "false", "no"}

    def _zones(
        self,
        daily: Sequence[Candle],
        atr_value: float,
        current_close: float | None = None,
        breakout_buffer: float = 0.0,
    ) -> list[Zone]:
        pivots = confirmed_pivots(daily, self.left, self.right)
        zones: list[Zone] = []
        tolerance = max(self.zone_atr * atr_value, 1e-12)
        for kind in ("low", "high"):
            clusters: list[list] = []
            for pivot in (p for p in pivots if p.kind == kind):
                match = next((cluster for cluster in clusters if abs(pivot.price - sum(p.price for p in cluster) / len(cluster)) <= tolerance), None)
                if match is None:
                    clusters.append([pivot])
                else:
                    match.append(pivot)
            for cluster in clusters:
                separated = []
                for pivot in cluster:
                    if not separated or pivot.index - separated[-1].index >= self.minimum_touch_separation:
                        separated.append(pivot)
                if len(separated) < self.minimum_touches:
                    continue
                prices = [p.price for p in separated]
                zone_kind = "support" if kind == "low" else "resistance"
                lower, upper = min(prices) - tolerance / 2, max(prices) + tolerance / 2
                broken = current_close is not None and (
                    current_close < lower - breakout_buffer if zone_kind == "support"
                    else current_close > upper + breakout_buffer
                )
                first_touch, last_touch = separated[0], separated[-1]
                age_days = max(0, (daily[-1].timestamp - datetime.fromisoformat(last_touch.timestamp)).days)
                if age_days > self.maximum_zone_age_days:
                    continue
                recency_score = 20 * max(0.0, 1 - age_days / max(self.maximum_zone_age_days, 1))
                separation_score = min(20.0, 5.0 * (len(separated) - 1))
                score = min(100.0, 20.0 * len(separated) + recency_score + separation_score - (25 if broken else 0))
                zones.append(Zone(
                    zone_kind, lower, upper, len(separated), score,
                    max(p.confirmation_index for p in separated), broken,
                    ("resistance" if zone_kind == "support" else "support") if broken else None,
                    first_touch.timestamp, last_touch.timestamp,
                ))
        return zones

    def evaluate(self, context: StrategyContext) -> TradeSetup | None:
        bars = context.bars_by_timeframe.get("4h", ())
        daily = context.bars_by_timeframe.get("1day", ())
        if len(bars) < 10 or len(daily) < 20:
            return None
        volatility = atr(daily)
        local_atr = atr(bars)
        if volatility is None or local_atr is None:
            return None
        current = bars[-1]
        previous = bars[-2]
        local_buffer = self.buffer_atr * local_atr
        zones = self._zones(daily, volatility, current.close, local_buffer)
        candidates: list[tuple[float, TradeSetup]] = []
        for zone in zones:
            if zone.score < self.minimum_score:
                continue
            buffer = local_buffer
            if zone.kind == "support":
                rejection = self.enable_support_rejection and not zone.broken and previous.close > zone.upper and current.low <= zone.upper and current.close > zone.upper and current.close > current.open
                break_indices = range(max(1, len(bars) - self.expiry - 1), len(bars) - 1)
                breakdown = self.enable_bear_breakdown and any(
                    bars[index - 1].close >= zone.lower - buffer and bars[index].close < zone.lower - buffer
                    for index in break_indices
                )
                retest = breakdown and current.high >= zone.lower and current.close < zone.lower and current.close < current.open
                if rejection:
                    entry, stop, target, side = current.close, zone.lower - buffer, min((z.lower for z in zones if z.kind == "resistance" and z.lower > current.close), default=None), "long"
                elif retest:
                    entry, stop, target, side = current.close, zone.upper + buffer, max((z.upper for z in zones if z.kind == "support" and z.upper < current.close), default=None), "short"
                else:
                    continue
            else:
                break_indices = range(max(1, len(bars) - self.expiry - 1), len(bars) - 1)
                breakout = self.enable_bull_breakout and any(
                    bars[index - 1].close <= zone.upper + buffer and bars[index].close > zone.upper + buffer
                    for index in break_indices
                )
                retest = breakout and current.low <= zone.upper and current.close > zone.upper and current.close > current.open
                rejection = self.enable_resistance_rejection and not zone.broken and previous.close < zone.lower and current.high >= zone.lower and current.close < zone.lower and current.close < current.open
                if rejection:
                    entry, stop, target, side = current.close, zone.upper + buffer, max((z.upper for z in zones if z.kind == "support" and z.upper < current.close), default=None), "short"
                elif retest:
                    entry, stop, target, side = current.close, zone.lower - buffer, min((z.upper for z in zones if z.kind == "resistance" and z.upper > current.close), default=None), "long"
                else:
                    continue
            if target is None or (side == "long" and not stop < entry < target) or (side == "short" and not target < entry < stop):
                continue
            zone_state = f"Role reversal to {zone.role_reversal} after close-through" if zone.broken else "Zone remains active"
            setup = TradeSetup(side=side, stop_loss=stop, targets=(target,), confirmations=(f"{zone.kind.title()} zone confirmed; {zone.touches} historical pivots; strength {zone.score:.0f}/100", zone_state, "Closed 4H price-action confirmation"), invalidation_conditions=("Decisive close through zone buffer", f"Retest expires after {self.expiry} 4H bars"), higher_timeframe_bias="neutral", entry_buffer_atr=0.0, valid_for_bars=1)
            candidates.append((abs(current.close - (zone.lower + zone.upper) / 2), setup))
        return min(candidates, key=lambda item: item[0])[1] if candidates else None

    def monitor(self, context: StrategyContext) -> dict | None:
        bars, daily = context.bars_by_timeframe.get("4h", ()), context.bars_by_timeframe.get("1day", ())
        if len(bars) < 10 or len(daily) < 20:
            return None
        volatility = atr(bars)
        daily_atr = atr(daily)
        if volatility is None or daily_atr is None:
            return None
        five_minute = context.bars_by_timeframe.get("5min", ())
        price = five_minute[-1].close if five_minute else bars[-1].close
        zones = self._zones(daily, daily_atr, price, float(os.getenv("SR_BUFFER_ATR", "0.10")) * volatility)
        if not zones:
            return None
        zone = min(zones, key=lambda item: abs((item.lower + item.upper) / 2 - price))
        distance = abs((zone.lower + zone.upper) / 2 - price) / volatility
        if distance > float(os.getenv("ACTIVE_MONITOR_APPROACH_ATR", "0.35")):
            return None
        return {"state": "WATCHING", "trigger": f"Approaching {zone.kind} zone", "level": (zone.lower + zone.upper) / 2, "zone_id": f"{zone.kind}:{zone.lower:.8f}:{zone.upper:.8f}", "distance_atr": distance, "touches": zone.touches, "strength": zone.score, "timeframe": "4h"}
