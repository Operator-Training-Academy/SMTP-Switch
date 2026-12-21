"""Provider selection: priority order + failover, capacity- and health-aware."""

from __future__ import annotations

from dataclasses import dataclass

from smtp_switch.config import ProviderConfig
from smtp_switch.dispatch.health import CircuitBreaker, health_key
from smtp_switch.dispatch.rate_limiter import RateLimiter, Reservation
from smtp_switch.logging_setup import get_logger
from smtp_switch.providers.registry import ProviderRegistry

log = get_logger("dispatch.router")


@dataclass(slots=True)
class RouteDecision:
    provider: str
    reservation: Reservation
    config: ProviderConfig
    transports: list[str]


class Router:
    def __init__(
        self,
        registry: ProviderRegistry,
        rate_limiter: RateLimiter,
        breaker: CircuitBreaker,
    ) -> None:
        self._registry = registry
        self._rl = rate_limiter
        self._breaker = breaker

    async def select(
        self, *, exclude: frozenset[str] = frozenset(), recipients: int = 1,
        allowed: frozenset[str] = frozenset(),
    ) -> RouteDecision | None:
        """Return the highest-priority provider that is up and has headroom.

        Reserves capacity on the chosen provider; the caller must later call
        ``rate_limiter.commit`` or ``rate_limiter.release`` for that reservation.
        """
        for cfg in self._registry.enabled_providers():
            name = cfg.name
            if allowed and name not in allowed:
                continue
            if name in exclude or self._registry.get(name) is not cfg:
                continue
            transports = [t for t in cfg.transport.split("_")
                          if self._breaker.is_available(health_key(name, t))]
            if not transports or self._breaker.cooling(name):
                continue

            reservation = await self._rl.try_reserve(name, recipients=recipients)
            if reservation is None:
                continue

            if (self._registry.get(name) is not cfg or not self._registry.is_enabled(name)
                    or self._breaker.cooling(name)):
                await self._rl.release(reservation)
                continue

            return RouteDecision(name, reservation, cfg, transports)

        return None

    def candidate_names(self) -> list[str]:
        return [p.name for p in self._registry.enabled_providers()]
