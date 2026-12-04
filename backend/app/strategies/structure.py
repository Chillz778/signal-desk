"""Causal pivot and price-structure helpers for swing strategies."""

from dataclasses import dataclass
from collections.abc import Sequence

from app.domain.models import Candle


@dataclass(frozen=True, slots=True)
class Pivot:
    kind: str
    price: float
    index: int
    timestamp: str
    confirmation_index: int
    confirmation_timestamp: str


def confirmed_pivots(candles: Sequence[Candle], left: int = 3, right: int = 3) -> tuple[Pivot, ...]:
    """Return pivots only at the index where all right-side bars are known."""
    if left < 1 or right < 1:
        raise ValueError("pivot left and right must be positive")
    result: list[Pivot] = []
    for confirmation in range(left + right, len(candles)):
        pivot_index = confirmation - right
        window = candles[pivot_index-left:pivot_index+right+1]
        candidate = candles[pivot_index]
        if all(candidate.high > bar.high for offset, bar in enumerate(window) if offset != left):
            result.append(Pivot("high", candidate.high, pivot_index, candidate.timestamp.isoformat(), confirmation, candles[confirmation].timestamp.isoformat()))
        if all(candidate.low < bar.low for offset, bar in enumerate(window) if offset != left):
            result.append(Pivot("low", candidate.low, pivot_index, candidate.timestamp.isoformat(), confirmation, candles[confirmation].timestamp.isoformat()))
    return tuple(sorted(result, key=lambda pivot: (pivot.confirmation_index, pivot.kind)))


def directional_structure(pivots: Sequence[Pivot]) -> str:
    highs = [p.price for p in pivots if p.kind == "high"][-2:]
    lows = [p.price for p in pivots if p.kind == "low"][-2:]
    if len(highs) < 2 or len(lows) < 2:
        return "neutral"
    if highs[-1] > highs[-2] and lows[-1] > lows[-2]:
        return "bullish"
    if highs[-1] < highs[-2] and lows[-1] < lows[-2]:
        return "bearish"
    return "neutral"
