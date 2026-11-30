"""``CoreBudget``: gigai-core's ``Budget`` over an unchanged ``GigBudget`` (G2).

Core's seam reserves before a call and settles after it with a ``ModelRequest``/``ModelResult``; ``GigBudget``
meters in USD against ``spend.json`` with ``reserve(usd, cap_usd=)`` and ``settle(reserved, actual)``. This class
only translates between the two, keeping ``steps.call``'s metering rules exactly: a call is estimated only when it
has a per-click cap (the price table is fetched for nothing else); an uncapped call reserves ``0.0`` and charges the
cost the provider reported; only a ``provider_reported`` cost replaces the estimate.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from gigai_core.budget import BudgetExceeded, CallCapExceeded, Reservation
from gigai_core.providers import ModelRequest, ModelResult

from .budget import BudgetExhausted, ClickCapExceeded, GigBudget


@dataclass(frozen=True)
class RequestView:
    """What ``GigBudget.estimate`` reads of a request: its prompt, system text, prior turns and output ceiling."""

    prompt: str
    system: str | None
    messages: tuple[Mapping[str, str], ...]
    max_output_tokens: int

    @classmethod
    def of(cls, request: ModelRequest) -> RequestView:
        turns = request.turns
        if not turns:
            return cls(prompt="", system=None, messages=(), max_output_tokens=request.settings.max_output_tokens)
        earlier = list(turns[:-1])
        system = earlier.pop(0).content if earlier and earlier[0].role == "system" else None
        return cls(
            prompt=turns[-1].content,
            system=system,
            messages=tuple({"role": turn.role, "content": turn.content} for turn in earlier),
            max_output_tokens=request.settings.max_output_tokens,
        )


UNMETERED = Reservation(estimate_usd=0.0, calls=0)
"""The reservation of a call ``steps.call`` never meters; ``settle`` sees ``calls == 0`` and does nothing."""


class CoreBudget:
    """Core's ``Budget`` over ``budget``; ``target_for(request)`` gives the priced object (``.model``,
    ``.max_output_tokens``, optional ``.free``) ``GigBudget.estimate`` takes, which the resolver supplies.

    ``reserve``/``settle`` meter exactly what ``steps.call`` meters (``steps.py:426,437``): a call on a ``free``
    (deterministic) target, or one with no per-call cap on a gig whose manifest declares no key, touches the
    ``GigBudget`` not at all (no ledger, no ``spend.json``). ``plan`` is the conservative pre-check the spec asks
    for and counts every planned call, free ones included, against the calls cap.
    """

    def __init__(self, budget: GigBudget, *, target_for: Callable[[ModelRequest], object]) -> None:
        self._budget = budget
        self._target_for = target_for

    @property
    def budget(self) -> GigBudget:
        return self._budget

    def estimate(self, request: ModelRequest) -> float:
        """The worst case ``request`` can cost on its target, in USD (``GigBudget.estimate``'s rule)."""

        return self._budget.estimate(RequestView.of(request), self._target_for(request))

    def plan(self, requests: Sequence[ModelRequest]) -> float:
        """Worst-case USD of ``requests`` together, refused (``BudgetExceeded``) when it cannot fit what is left.

        Read-only: nothing is charged and no file is written. Estimates are made only under a USD cap (a calls-only
        cap needs no price); a target marked ``free`` (a deterministic one, which ``steps.call`` never estimates)
        counts as $0, any other model without a price is refused (``PriceUnknownError`` chained, nothing guessed);
        the calls cap is checked against the count.
        """

        try:
            left = self._budget.remaining()
            total = 0.0
            if left.usd is not None:
                total = round(sum(self._planned_estimate(request) for request in requests), 6)
                if total > left.usd:
                    raise BudgetExhausted(f"{self._budget.gig}: ${total:.4f} does not fit the remaining ${left.usd:.4f}")
            if left.calls is not None and len(requests) > left.calls:
                raise BudgetExhausted(f"{self._budget.gig}: {len(requests)} calls do not fit the remaining {left.calls}")
        except BudgetExhausted as exc:
            raise BudgetExceeded(str(exc)) from exc
        return total

    def _planned_estimate(self, request: ModelRequest) -> float:
        target = self._target_for(request)
        if getattr(target, "free", False):
            return 0.0
        return self._budget.estimate(RequestView.of(request), target)

    def reserve(self, request: ModelRequest, *, cap_usd: float | None = None) -> Reservation:
        """``steps.call``'s pre-charge: estimate only under ``cap_usd``, then ``GigBudget.reserve``.

        Unmetered (``UNMETERED``, nothing charged): a free target, or no cap on a key-less gig.
        """

        if getattr(self._target_for(request), "free", False) or (cap_usd is None and self._budget.key is None):
            return UNMETERED
        try:
            estimate = self.estimate(request) if cap_usd is not None else 0.0
            self._budget.reserve(estimate, cap_usd=cap_usd)
        except ClickCapExceeded as exc:
            raise CallCapExceeded(str(exc)) from exc
        except BudgetExhausted as exc:
            raise BudgetExceeded(str(exc)) from exc
        return Reservation(estimate_usd=estimate)

    def settle(self, reservation: Reservation, result: ModelResult | None) -> None:
        """``steps.call``'s settle: only a ``provider_reported`` cost replaces the estimate; a failed call keeps it.

        An unmetered reservation (``calls == 0``) settles nothing.
        """

        if reservation.calls == 0:
            return
        actual = result.cost_usd if result is not None and result.cost_status == "provider_reported" else None
        self._budget.settle(reservation.estimate_usd, actual)


__all__ = ["CoreBudget", "RequestView"]
