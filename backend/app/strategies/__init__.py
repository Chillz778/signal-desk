"""Strategy catalog; modules remain independently testable and configurable."""

from app.backtesting.models import Strategy
from app.strategies.smc_swing import SMCSwingStrategy
from app.strategies.support_resistance import SupportResistanceStrategy

STRATEGY_CLASSES: dict[str, type[Strategy]] = {
    strategy.name: strategy
    for strategy in (
        SMCSwingStrategy,
        SupportResistanceStrategy,
    )
}


def build_strategy(name: str) -> Strategy:
    try:
        return STRATEGY_CLASSES[name]()
    except KeyError as exc:
        raise ValueError(f"Unknown strategy: {name}") from exc
