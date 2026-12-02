"""Token use as the board shows it: this project in total, and everything this calendar month. Derived from the event log like all else:
nothing is stored, so "resetting" each month is only where the month's line is drawn."""
from __future__ import annotations

from datetime import datetime, timezone


def month_since(now: datetime | None = None) -> tuple[str, str]:
    """(the start of the current calendar month as an event timestamp, a label such as "2026-12"). Months are the machine's local ones: the
    first of the month at 00:00 where this runs. Event timestamps are UTC ISO strings with milliseconds, so the same format compares as text."""
    now = now or datetime.now().astimezone()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).isoformat(timespec="milliseconds"), f"{start.year}-{start.month:02d}"


def usage_row(calls: int, tokens_in: int, tokens_out: int, cost_usd: float) -> dict:
    return {"calls": int(calls), "tokens_in": int(tokens_in), "tokens_out": int(tokens_out), "tokens": int(tokens_in) + int(tokens_out), "cost_usd": round(float(cost_usd), 6)}
