"""compare_options (D46): rank 2 to 5 quoted options of one kind for a trip, with a reason.

Read-only: it reads quotes, their inventory and the trip's ledger totals, and writes nothing.
The score is deterministic (same input, same output):

  Each option gets component scores from 0 to 100, scaled across the options compared:
    price   cheapest 100, dearest 0
    time    flights: earliest arrival 100, latest 0, and 0 for a late arrival (00:00 to
            06:00 IST, the same rule as repairs); activities: earliest start 100. Not for stays.
    rating  highest 100, lowest 0. Stays and activities only.
    budget  100 if it fits the trip's remaining budget, 0 if not.
  When every option has the same value for a component, all score 100 on it.
  score = sum(weight x component score), with the priority's weights below rescaled so the
  weights of the components that exist for the kind sum to 1.
  Ties go to the lower price, then to the order the quote_ids were given.

Late-arrival rule (D47): when the top-scoring option is a flight landing 00:00 to 06:00 IST and
the priority is not 'cheapest', the highest-scoring option without a late arrival that fits the
remaining budget and costs at most LATE_GAP_PCT (30%) more goes first instead. Scores are not
changed; only the order is. Under 'cheapest' the cheapest still goes first, with the warning in
the first sentence of the explanation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from receipts.domain import quotes as quote_mod
from receipts.domain import trips
from receipts.domain.cities import BY_CODE
from receipts.domain.formatting import check_choice, inr, ist, ist_time
from receipts.domain.itinerary import lands_after_midnight
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import Inventory, QuoteLine

WEIGHTS: dict[str, dict[str, float]] = {
    "balanced":   {"price": 0.40, "time": 0.25, "rating": 0.25, "budget": 0.10},
    "cheapest":   {"price": 0.70, "time": 0.10, "rating": 0.10, "budget": 0.10},
    "earliest":   {"price": 0.10, "time": 0.70, "rating": 0.10, "budget": 0.10},
    "best_rated": {"price": 0.10, "time": 0.10, "rating": 0.70, "budget": 0.10},
}
PRIORITIES = tuple(WEIGHTS)
COMPONENTS = {"flight": ("price", "time", "budget"),
              "stay": ("price", "rating", "budget"),
              "activity": ("price", "time", "rating", "budget"),
              # D58: ground transport compares like flights (no ratings)
              "train": ("price", "time", "budget"),
              "bus": ("price", "time", "budget"),
              "cab": ("price", "time", "budget")}
# The component each priority is about. A priority whose component the kind lacks (rating for
# flights, time for stays) is never offered as a condition (D47).
FOCUS = {"cheapest": "price", "earliest": "time", "best_rated": "rating", "balanced": None}
LATE_GAP_PCT = 30
MIN_OPTIONS, MAX_OPTIONS = 2, 5
HOW_SCORED = (
    "Each option gets 0-100 per component, scaled across the options compared: price "
    "(cheapest 100), time (earliest arrival or start 100; a flight landing 00:00-06:00 scores "
    "0), rating (highest 100), budget (100 if it fits the remaining budget, else 0). Equal "
    "values all score 100. The score is the weighted sum, with the priority's weights rescaled "
    "to the components this kind has. Ties go to the lower price, then the order given. Unless "
    "the priority is 'cheapest', a flight landing 00:00-06:00 does not go first when an option "
    "without a late arrival fits the budget and costs at most 30% more; that option goes first "
    "and the scores stay as they are.")


@dataclass
class Option:
    index: int
    quote_id: str
    kind: str
    name: str
    what: str
    price: int
    starts: datetime
    ends: datetime
    rating: float | None
    expires: datetime
    late: bool = False
    over_by: int = 0
    parts: dict[str, float] = field(default_factory=dict)
    score: float = 0.0


# --- input ---------------------------------------------------------------------------


def _ids(quote_ids: Any) -> list[str]:
    if not isinstance(quote_ids, list) or not all(isinstance(q, str) for q in quote_ids):
        raise DomainError("quote_ids must be a list of 2 to 5 quote_ids from one search, "
                          "e.g. ['q_Ab3...', 'q_Cd4...'].",
                          ["Pass the quote_ids of the options the user is choosing between",
                           "Run the search again if you no longer have them"])
    ids = [q.strip() for q in quote_ids]
    if not MIN_OPTIONS <= len(ids) <= MAX_OPTIONS:
        raise DomainError(
            f"compare_options needs 2 to 5 quote_ids; got {len(ids)}.",
            ["Pick the 2 to 5 options the user is choosing between",
             "With one option, just show it; with more than 5, narrow the search first"])
    seen = [q for i, q in enumerate(ids) if q in ids[:i]]
    if seen:
        raise DomainError(f"quote_id '{seen[0]}' is listed twice. Each option must be "
                          "different.", ["List each quote_id once",
                                         "Pick another option from the search results"])
    return ids


def _load(session: Session, ids: list[str], now: datetime) -> list[Option]:
    out = []
    for i, qid in enumerate(ids):
        q = quote_mod.get_valid_quote(session, qid, now)  # unknown or expired: "search again"
        inv = session.scalars(
            select(Inventory).join(QuoteLine, QuoteLine.inventory_id == Inventory.id)
            .where(QuoteLine.quote_id == q.id).order_by(Inventory.starts_at)).all()
        first = inv[0]
        if first.origin_code:  # flights, trains, buses, intercity cabs (D58)
            what = (f"{first.title}, {BY_CODE[first.origin_code].name} to "
                    f"{BY_CODE[first.city_code].name}")
        elif q.kind == "stay":
            what = f"{first.title}, {BY_CODE[first.city_code].name}, {len(inv)} night(s)"
        else:
            what = f"{first.title}, {BY_CODE[first.city_code].name}"
        out.append(Option(
            index=i, quote_id=q.id, kind=q.kind, name=first.title, what=what,
            price=int(q.price_paise), starts=first.starts_at,
            ends=max(x.ends_at for x in inv),
            rating=float(first.rating) if first.rating is not None else None,
            expires=q.expires_at))
    kinds = sorted({o.kind for o in out})
    if len(kinds) > 1:
        raise DomainError(
            "compare_options compares options of one kind, but these mix "
            f"{' and '.join(k + 's' for k in kinds)}.",
            ["Compare flights with flights, stays with stays, activities with activities",
             "Call compare_options once per kind"])
    started = [o for o in out if o.starts <= now]
    if started:
        raise DomainError(f"{started[0].name} has already started ({ist(started[0].starts)}), "
                          "so it can't be booked or compared.",
                          ["Run the search again for options that haven't started",
                           "Leave that option out"])
    return out


# --- scoring -------------------------------------------------------------------------


def _scale(values: list[float], higher_is_better: bool) -> list[float]:
    lo, hi = min(values), max(values)
    if hi == lo:
        return [100.0] * len(values)
    return [100.0 * ((v - lo) if higher_is_better else (hi - v)) / (hi - lo) for v in values]


def weights_for(kind: str, priority: str) -> dict[str, float]:
    base = {c: WEIGHTS[priority][c] for c in COMPONENTS[kind]}
    total = sum(base.values())
    return {c: w / total for c, w in base.items()}


def rank(opts: list[Option], priority: str, remaining: int, *,
         late_penalty: bool = True) -> list[Option]:
    """Score a copy of the options and return them best first. Pure and deterministic."""
    kind = opts[0].kind
    w = weights_for(kind, priority)
    scored = [Option(**{**o.__dict__, "parts": {}}) for o in opts]
    comps: dict[str, list[float]] = {
        "price": _scale([o.price for o in scored], higher_is_better=False),
        "budget": [100.0 if o.price <= remaining else 0.0 for o in scored],
    }
    if "time" in w:
        when = [(o.ends if kind == "flight" else o.starts).timestamp() for o in scored]
        comps["time"] = _scale(when, higher_is_better=False)
        if kind == "flight" and late_penalty:
            comps["time"] = [0.0 if o.late else s for o, s in zip(scored, comps["time"])]
    if "rating" in w:
        comps["rating"] = _scale([o.rating or 0.0 for o in scored], higher_is_better=True)
    for i, o in enumerate(scored):
        o.parts = {c: comps[c][i] for c in w}
        o.score = sum(w[c] * o.parts[c] for c in w)
    return sorted(scored, key=lambda o: (-o.score, o.price, o.index))


def applies(priority: str, kind: str) -> bool:
    """Whether a priority means anything for this kind (flights have no rating, stays no
    time)."""
    return FOCUS[priority] is None or FOCUS[priority] in COMPONENTS[kind]


def _late_swap(ranked: list[Option], priority: str, remaining: int) -> Option | None:
    """The option that goes first instead of a late-arrival flight, if the rule applies."""
    top = ranked[0]
    if priority == "cheapest" or not top.late:
        return None
    return next((o for o in ranked[1:] if not o.late and o.price <= remaining
                 and o.price * 100 <= top.price * (100 + LATE_GAP_PCT)), None)


def choose(opts: list[Option], priority: str, remaining: int, *,
           late_penalty: bool = True) -> list[Option]:
    """The final order: rank by score, then the late-arrival rule (D47). With
    late_penalty=False (arriving after midnight is fine) neither the time penalty nor the rule
    applies."""
    ranked = rank(opts, priority, remaining, late_penalty=late_penalty)
    swap = _late_swap(ranked, priority, remaining) if late_penalty else None
    if swap is None:
        return ranked
    return [swap] + [o for o in ranked if o.quote_id != swap.quote_id]


def _pct(part: int, whole: int) -> int:
    return int((Fraction(part * 100, whole) + Fraction(1, 2)) // 1)


# --- words ---------------------------------------------------------------------------


def _hm(minutes: float) -> str:
    h, m = divmod(int(round(abs(minutes))), 60)
    return (f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min")


def _when_phrase(o: Option) -> str:
    return (f"lands at {ist_time(o.ends)}" if o.kind == "flight"
            else f"starts at {ist_time(o.starts)}" if o.kind == "activity" else "")


def _versus(r: Option, b: Option) -> str:
    """What the runner-up has over the best, in real figures."""
    bits = []
    if r.price < b.price:
        bits.append(f"it is {inr(b.price - r.price)} cheaper")
    elif r.price > b.price:
        bits.append(f"it costs {inr(r.price - b.price)} more")
    if r.kind != "stay":
        ra, ba = (r.ends, b.ends) if r.kind == "flight" else (r.starts, b.starts)
        diff = (ra - ba).total_seconds() / 60
        verb = "lands" if r.kind == "flight" else "starts"
        if diff:
            bits.append(f"{verb} {_hm(diff)} {'earlier' if diff < 0 else 'later'}")
    if r.rating is not None and b.rating is not None and r.rating != b.rating:
        bits.append(f"is rated {r.rating:g} against {b.rating:g}")
    return ", ".join(bits)


PRIORITY_WORDS = {"cheapest": "price matters most",
                  "earliest": "the earliest time matters most",
                  "best_rated": "rating matters most"}


def priority_words(priority: str, kind: str) -> str:
    if priority != "balanced":
        return PRIORITY_WORDS[priority]
    parts = [c for c in ("price", "time", "rating") if c in COMPONENTS[kind]]
    return "you weigh " + ", ".join(parts[:-1]) + " and " + parts[-1] + " together"


def runner_up_wins_if(opts: list[Option], priority: str, remaining: int) -> str:
    kind = opts[0].kind
    ranked = choose(opts, priority, remaining)
    best, runner = ranked[0], ranked[1]
    ifs: list[str] = []
    if runner.price > remaining:
        extra = runner.price - remaining
        if choose(opts, priority, remaining + extra)[0].quote_id == runner.quote_id:
            ifs.append(f"if you can spend {inr(extra)} more")
    if runner.late and choose(opts, priority, remaining, late_penalty=False)[0].quote_id == \
            runner.quote_id:
        ifs.append(f"if arriving after midnight is fine (it lands at {ist_time(runner.ends)})")
    flips = [f"if {priority_words(p, kind)}" for p in PRIORITIES
             if p != priority and applies(p, kind)
             and choose(opts, p, remaining)[0].quote_id == runner.quote_id]
    if flips:
        vs = _versus(runner, best)
        flips[-1] += f" ({vs})" if vs else ""     # the same figures once, after the last
        ifs += flips
    if not ifs:
        return ("The runner-up doesn't win under any priority, even with more budget"
                + (f": {_versus(runner, best)}." if _versus(runner, best) else "."))
    return "The runner-up wins " + ", or ".join(ifs) + "."


def _flags(o: Option) -> list[str]:
    out = []
    if o.late:
        out.append(f"lands at {ist_time(o.ends)}, late check-in needed")
    if o.over_by > 0:
        out.append(f"over the remaining budget by {inr(o.over_by)}")
    return out


def _why_best(best: Option, opts: list[Option]) -> str:
    others = [o for o in opts if o.quote_id != best.quote_id]
    reasons = []
    on_time = [o for o in others if not o.late]
    if all(best.price < o.price for o in others):
        reasons.append(f"cheapest at {inr(best.price)}")
    elif all(best.price <= o.price for o in others):
        reasons.append(f"joint cheapest at {inr(best.price)}")
    elif not best.late and len(on_time) < len(others) and \
            all(best.price < o.price for o in on_time):
        reasons.append(f"the cheapest without a late arrival at {inr(best.price)}")
    if best.kind != "stay":
        t = (lambda o: o.ends) if best.kind == "flight" else (lambda o: o.starts)
        if all(t(best) < t(o) for o in others):
            reasons.append(("earliest to land" if best.kind == "flight" else "earliest to start")
                           + f", at {ist_time(t(best))}")
    if best.rating is not None and all(best.rating > (o.rating or 0) for o in others):
        reasons.append(f"highest rated at {best.rating:g}")
    if best.over_by == 0 and any(o.over_by > 0 for o in others):
        reasons.append("within the remaining budget")
    if not reasons:
        bits = [inr(best.price)]
        if best.kind != "stay":
            bits.append(_when_phrase(best))
        if best.rating is not None:
            bits.append(f"rated {best.rating:g}")
        reasons.append("the best balance: " + ", ".join(bits))
    return " and ".join([", ".join(reasons[:-1]), reasons[-1]] if len(reasons) > 1 else reasons)


def explanation(best: Option, opts: list[Option], wins_if: str, *,
                passed_over: Option | None = None, priority: str = "balanced",
                remaining: int | None = None) -> str:
    """One plain paragraph from the real figures. A late arrival of the best option is in the
    first sentence; an option passed over by the late-arrival rule is named with the real
    price gap."""
    s = f"{best.name} is the best pick: {_why_best(best, opts)}"
    if best.late:
        s += f", but it lands at {ist_time(best.ends)} and needs a late check-in"
    s += "."
    if passed_over is not None:
        gap = best.price - passed_over.price
        s += (f" {passed_over.name} is {inr(gap)} cheaper but lands at "
              f"{ist_time(passed_over.ends)} and needs a late check-in, so {best.name} goes "
              f"first at {_pct(gap, passed_over.price)}% more.")
    elif best.late and priority != "cheapest" and remaining is not None:
        alt = min((o for o in opts if not o.late and o.price <= remaining),
                  key=lambda o: (o.price, o.index), default=None)
        if alt is not None:
            gap = alt.price - best.price
            s += (f" The cheapest option without a late arrival, {alt.name}, costs {inr(gap)} "
                  f"more ({_pct(gap, best.price)}%), above the {LATE_GAP_PCT}% limit.")
    if best.over_by > 0:
        s += f" Note: it is over the remaining budget by {inr(best.over_by)}."
    return " ".join((s + " " + wins_if).split())


# --- the tool ------------------------------------------------------------------------


def compare(session: Session, *, trip_id: str, quote_ids: Any, priority: str | None,
            now: datetime) -> dict[str, Any]:
    trip = trips.get(session, trip_id)
    pr = check_choice(priority or "balanced", "priority", PRIORITIES)
    opts = _load(session, _ids(quote_ids), now)
    tot = totals(session, trip.id)
    remaining = tot.remaining_paise
    for o in opts:
        o.late = o.kind == "flight" and lands_after_midnight(o.ends)
        o.over_by = max(0, o.price - remaining)
    by_score = rank(opts, pr, remaining)
    ranked = choose(opts, pr, remaining)
    passed_over = by_score[0] if ranked[0].quote_id != by_score[0].quote_id else None
    w = weights_for(opts[0].kind, pr)
    wins_if = runner_up_wins_if(opts, pr, remaining)
    best, runner = ranked[0], ranked[1]

    def view(n: int, o: Option) -> dict[str, Any]:
        v: dict[str, Any] = {
            "rank": n, "quote_id": o.quote_id, "what": o.what,
            "when": f"{ist(o.starts)} to {ist(o.ends)}", "price": inr(o.price),
            "score": round(o.score, 1),
            "breakdown": {c: {"score": round(o.parts[c], 1), "weight": round(w[c], 3)}
                          for c in w},
            "fits_budget": o.over_by == 0,
            "flags": _flags(o),
            "quote_expires_at": ist(o.expires),
        }
        if o.rating is not None:
            v["rating"] = o.rating
        return v

    return {
        "ok": True,
        "source": "sample data",
        "trip_id": trip.id,
        "kind": opts[0].kind,
        "priority": pr,
        "ranked": [view(n, o) for n, o in enumerate(ranked, start=1)],
        "best": {"quote_id": best.quote_id, "what": best.what},
        "runner_up": {"quote_id": runner.quote_id, "what": runner.what},
        "runner_up_wins_if": wins_if,
        "explanation": explanation(best, opts, wins_if, passed_over=passed_over, priority=pr,
                                   remaining=remaining),
        "how_scored": HOW_SCORED,
        "next_step": (
            "Read the explanation to the user as it is, with each option's flags, and say why "
            "the best one wins. Compare only, never book from here: to book the user's choice, "
            "call book_item(trip_id, quote_id), which asks for their yes first. Quotes expire "
            "at quote_expires_at; after that, search again."),
        "changed": "Nothing: compare_options only reads. Nothing was booked or held.",
        "trip_total": inr(tot.net_paise),
        "remaining_budget": inr(remaining),
    }
