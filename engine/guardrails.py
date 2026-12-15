"""
Limits BotService enforces on every strategy it starts, whichever front end
asks for it: `cli.py run`, the daemon's API, the CLI client, or an MCP
server later.

- Paper and testnet only. Every exchange client reports whether it trades on
  a paper or testnet account, and a client that doesn't is refused before any
  strategy uses it. There is no switch to allow live trading.
- balance_pct at most TRADINGBOT_MAX_BALANCE_PCT per strategy (default 10).
- At most TRADINGBOT_MAX_STRATEGIES strategies running at once (default 5).

With the defaults, the strategies can commit at most about half the balance
at once (5 strategies x 10 %).
"""

import os
from dataclasses import dataclass
from typing import Any, Dict, Mapping

from engine.factory import StrategyConfigError

MAX_BALANCE_PCT_VARIABLE = "TRADINGBOT_MAX_BALANCE_PCT"
MAX_STRATEGIES_VARIABLE = "TRADINGBOT_MAX_STRATEGIES"


class GuardrailError(StrategyConfigError):
    """A request is valid but goes beyond a limit, or a limit itself is set to a value that makes no sense."""


@dataclass(frozen=True)
class Limits:
    max_balance_pct: float = 10.0
    max_strategies: int = 5

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "Limits":
        """The defaults, overridden by the environment variables. :raises GuardrailError: A value is invalid."""
        max_balance_pct = cls.max_balance_pct
        text = environ.get(MAX_BALANCE_PCT_VARIABLE)
        if text:
            try:
                max_balance_pct = float(text)
            except ValueError:
                max_balance_pct = float("nan")
            if not 0 < max_balance_pct <= 100:  # Also false for nan
                raise GuardrailError(f"{MAX_BALANCE_PCT_VARIABLE} must be a number above 0 and at most 100, "
                                     f"not {text!r}")

        max_strategies = cls.max_strategies
        text = environ.get(MAX_STRATEGIES_VARIABLE)
        if text:
            try:
                max_strategies = int(text)
            except ValueError:
                max_strategies = 0
            if max_strategies < 1:
                raise GuardrailError(f"{MAX_STRATEGIES_VARIABLE} must be a whole number of at least 1, "
                                     f"not {text!r}")

        return cls(max_balance_pct, max_strategies)

    def check_paper(self, exchange: str, client: Any) -> None:
        """:raises GuardrailError: The client would trade on a live account (or doesn't say)."""
        if getattr(client, "paper", False) is not True:
            raise GuardrailError(f"The {exchange} client is not on a paper or testnet account; this project "
                                 f"only trades on paper and testnet accounts")

    def check_count(self, running: int, starting: int) -> None:
        """:raises GuardrailError: Starting this many more strategies would go over max_strategies."""
        if running + starting > self.max_strategies:
            raise GuardrailError(f"{running} of at most {self.max_strategies} strategies are running, so "
                                 f"{starting} more can't start (limit: {MAX_STRATEGIES_VARIABLE})")

    def check_balance_pct(self, balance_pct: float) -> None:
        """:raises StrategyConfigError: balance_pct is 0 or less. :raises GuardrailError: It is over the limit."""
        if not balance_pct > 0:
            raise StrategyConfigError(f"balance_pct must be above 0, not {balance_pct:g}")
        if balance_pct > self.max_balance_pct:
            raise GuardrailError(f"balance_pct {balance_pct:g} is over the limit of {self.max_balance_pct:g} % "
                                 f"per strategy (limit: {MAX_BALANCE_PCT_VARIABLE})")

    def as_dict(self) -> Dict[str, Any]:
        return {"paper_only": True, "max_balance_pct": self.max_balance_pct, "max_strategies": self.max_strategies}
