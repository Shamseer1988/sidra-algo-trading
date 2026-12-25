"""The Manual Desk's own settings, one ``application_settings`` row.

Every allocation is a percentage of ``capital``, so changing the capital changes
every rupee limit with it. ``limits`` is that arithmetic, for the screen.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApplicationSetting

SETTINGS_KEY = "manual_desk"


class ManualDeskSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: bool = False
    capital: float = Field(default=500_000, ge=10_000, le=1_000_000_000)
    # Allocation, % of capital (approved by Shamseer, 24 Dec 2026).
    risk_per_trade_percent: float = Field(default=0.75, ge=0.1, le=3)
    max_position_percent: float = Field(default=20, ge=1, le=100)
    max_sector_percent: float = Field(default=30, ge=1, le=100)
    max_open_risk_percent: float = Field(default=4, ge=0.1, le=20)
    monthly_loss_stop_percent: float = Field(default=6, ge=0.5, le=30)
    max_positions: int = Field(default=7, ge=1, le=30)
    # The most that may be invested in a strong, a sideways and a weak market.
    invested_strong_percent: float = Field(default=90, ge=0, le=100)
    invested_range_percent: float = Field(default=50, ge=0, le=100)
    invested_weak_percent: float = Field(default=20, ge=0, le=100)
    # The part of the usual risk a new trade may carry, by market (approved 25 Dec 2026).
    risk_multiplier_strong: float = Field(default=1.0, ge=0, le=1)
    risk_multiplier_range: float = Field(default=0.67, ge=0, le=1)
    risk_multiplier_narrow: float = Field(default=0.33, ge=0, le=1)
    risk_multiplier_weak: float = Field(default=0.0, ge=0, le=1)
    # Price lost on each side of a trade, assumed when the scorecard follows an idea.
    slippage_bps: float = Field(default=0, ge=0, le=50)
    # One order against the share's average daily traded value.
    max_turnover_percent: float = Field(default=1, ge=0.1, le=5)
    # What is looked at, and how much of it reaches the AI.
    universe: Literal["WATCHLIST", "NIFTY200"] = "WATCHLIST"
    candidates: int = Field(default=40, ge=20, le=60)
    max_ideas: int = Field(default=5, ge=1, le=10)
    max_holding_days: int = Field(default=15, ge=5, le=30)
    ai_model: Literal["claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5"] = "claude-sonnet-5-6"
    ai_web_search: bool = True
    # Plans, warnings and paper trades on Telegram.
    telegram: bool = True

    @model_validator(mode="after")
    def consistent(self) -> ManualDeskSettings:
        if self.risk_per_trade_percent > self.max_open_risk_percent:
            raise ValueError("Risk per trade cannot be more than the total open risk.")
        if self.max_position_percent > self.max_sector_percent:
            raise ValueError("The limit for one share cannot be more than the limit for one sector.")
        if not self.invested_weak_percent <= self.invested_range_percent <= self.invested_strong_percent:
            raise ValueError("Invested limits must not rise as the market weakens (strong, then range, then weak).")
        if not (
            self.risk_multiplier_weak
            <= self.risk_multiplier_narrow
            <= self.risk_multiplier_range
            <= self.risk_multiplier_strong
        ):
            raise ValueError("The risk taken must not rise as the market weakens.")
        return self


def limits(s: ManualDeskSettings) -> dict[str, float]:
    """The percentages in rupees, at the current capital."""

    def rupees(percent: float) -> float:
        return round(s.capital * percent / 100, 2)

    return {
        "risk_per_trade": rupees(s.risk_per_trade_percent),
        "max_position": rupees(s.max_position_percent),
        "max_sector": rupees(s.max_sector_percent),
        "max_open_risk": rupees(s.max_open_risk_percent),
        "monthly_loss_stop": rupees(s.monthly_loss_stop_percent),
    }


async def load(session: AsyncSession) -> ManualDeskSettings:
    """The saved settings, or the defaults (off). An unreadable row counts as off."""
    row = await session.get(ApplicationSetting, SETTINGS_KEY)
    if row is None or not isinstance(row.value, dict):
        return ManualDeskSettings()
    try:
        return ManualDeskSettings.model_validate(row.value)
    except ValueError:
        return ManualDeskSettings()
