"""
Short, medium and long-term outlook for one assessment run.

Each window is a span of years inside the run's own period, averaged per
calendar month exactly as the baseline-versus-future comparison does it
(window_summary), and compared with a "recent past" window.

Every window spans several years on purpose. The data is one climate model
run: its 2027 is one plausible 2027, not a forecast of the real one, so only
multi-year averages carry the climate signal. The annual spread reported with
each window shows how far single years inside it differ, which is the visible
reason the windows are not single years.
"""

from django.db.models import Avg, Count
from django.db.models.functions import ExtractMonth, ExtractYear
from django.utils import timezone

from lumenix.services.assessment import RELATIVE_CHANGE_FLOOR, month_deltas, window_summary

# Same floor as the comparison chart, for the same reason.
MIN_WINDOW_YEARS = 5
RECENT_PAST_YEARS = 20
SHORT_TERM_YEARS = 10
# Named periods, used when the run covers them. Mid-century matches the IPCC
# AR6 mid-term (2041-2060). AR6's long term is 2081-2100; the data ends in
# 2095, so the long term here is the last twenty years the data has.
MID_CENTURY = (2041, 2060)
END_OF_DATA = (2076, 2095)

KEYS = ("recent", "short", "medium", "long")
HORIZONS = ("short", "medium", "long")
LABELS = {"recent": "Recent past", "short": "Short term", "medium": "Medium term", "long": "Long term"}


class OutlookError(ValueError):
    """A window the user asked for that cannot be computed; the message is shown to them."""


def current_year():
    """The year the outlook counts from. A function so tests can pin it."""
    return timezone.localdate().year


def default_windows(lo, hi, this_year):
    """
    Windows for a run whose data covers the years lo..hi.

    - Recent past: up to 20 years ending the year before this one.
    - Horizons: the named periods if the run reaches from this year to the end
      of the data; otherwise the run's future years split into equal windows -
      three if there are 15 or more, two for 10-14, one for 5-9, none below.

    Returns a dict over KEYS; a window the run cannot host is None.
    """
    windows = dict.fromkeys(KEYS)

    recent = (max(lo, this_year - RECENT_PAST_YEARS), min(hi, this_year - 1))
    if recent[1] - recent[0] + 1 >= MIN_WINDOW_YEARS:
        windows["recent"] = recent

    f_start, f_end = max(lo, this_year), hi
    named = {"short": (this_year, this_year + SHORT_TERM_YEARS - 1), "medium": MID_CENTURY, "long": END_OF_DATA}
    if f_start == this_year and f_end >= END_OF_DATA[1] and named["short"][1] < MID_CENTURY[0]:
        windows.update(named)
        return windows

    span = f_end - f_start + 1
    count = min(len(HORIZONS), max(span, 0) // MIN_WINDOW_YEARS)
    start = f_start
    for i, key in enumerate(HORIZONS[:count]):
        size = span // count + (1 if i < span % count else 0)
        windows[key] = (start, start + size - 1)
        start += size
    return windows


def unavailable_reason(lo, hi, this_year):
    """Why a run cannot show an outlook, in words for the user; empty when it can."""
    future = hi - max(lo, this_year) + 1
    if future >= MIN_WINDOW_YEARS:
        return ""
    # "Duplicate", not "run again": a rerun keeps the run's inputs frozen, so only
    # a duplicated situation can move the end date.
    if hi < this_year:
        return (f"This run ends in {hi}. An outlook needs an end date of {this_year + MIN_WINDOW_YEARS - 1} "
                f"or later; duplicate the situation to change its period.")
    return (f"This run covers only {future} year(s) from {this_year} on and an outlook needs at least "
            f"{MIN_WINDOW_YEARS}; duplicate the situation with a later end date.")


def parse_overrides(params):
    """Years the user changed, from <key>_start / <key>_end query parameters."""
    out = {}
    for key in KEYS:
        raw_start = (params.get(f"{key}_start") or "").strip()
        raw_end = (params.get(f"{key}_end") or "").strip()
        if not raw_start and not raw_end:
            continue
        if not raw_start or not raw_end:
            raise OutlookError(f"{LABELS[key]}: give both a start and an end year.")
        for raw in (raw_start, raw_end):
            if not raw.isdigit() or not 1900 <= int(raw) <= 2100:
                raise OutlookError(f"{LABELS[key]}: years must be between 1900 and 2100.")
        out[key] = (int(raw_start), int(raw_end))
    return out


def validate(windows, lo, hi):
    """Each window long enough and inside the run, and the windows in order without overlapping."""
    previous = None
    for key in KEYS:
        window = windows.get(key)
        if window is None:
            continue
        start, end = window
        label = LABELS[key]
        if end < start:
            raise OutlookError(f"{label} ends before it starts.")
        if end - start + 1 < MIN_WINDOW_YEARS:
            raise OutlookError(
                f"{label} must cover at least {MIN_WINDOW_YEARS} years - a single year shows weather, not climate."
            )
        if start < lo or end > hi:
            raise OutlookError(f"{label} must lie within {lo}–{hi}, the years this run has data for.")
        if previous and start <= previous[1]:
            raise OutlookError(
                f"{label} must start after the {LABELS[previous[0]].lower()} ends ({previous[1]}): "
                f"the windows stay in order and do not overlap."
            )
        previous = (key, end)


def resolve_windows(lo, hi, this_year, overrides):
    windows = default_windows(lo, hi, this_year)
    windows.update(overrides)
    validate(windows, lo, hi)
    return windows


def annual_spread(qs, start_year, end_year):
    """
    Lowest and highest annual mean inside a window, over complete years only.

    A year counts only if all twelve months are present: a run that starts in
    June would otherwise contribute a summer-only "year" and inflate the top.
    """
    rows = (
        # order_by() first: the records' default ordering would join observed_on
        # into the GROUP BY and turn every day into its own "year".
        qs.order_by()
        .filter(observed_on__year__gte=start_year, observed_on__year__lte=end_year)
        .annotate(year=ExtractYear("observed_on"))
        .values("year")
        .annotate(value=Avg("growth_potential_auc"), months=Count(ExtractMonth("observed_on"), distinct=True))
        .order_by("year")
    )
    years = [
        (r["year"], r["value"]) for r in rows
        if r["months"] == 12 and r["value"] is not None and r["value"] == r["value"]  # NaN-safe
    ]
    if len(years) < 2:
        return None
    low = min(years, key=lambda y: y[1])
    high = max(years, key=lambda y: y[1])
    return {
        "low": round(low[1], 4), "low_year": low[0],
        "high": round(high[1], 4), "high_year": high[0],
        "years": len(years),
    }


def change_against(reference, window):
    """How one window differs from the recent past, overall and month by month."""
    deltas = month_deltas(reference["months"], window["months"])
    base, value = reference["mean"], window["mean"]
    t0, t1 = reference["mean_temperature_c"], window["mean_temperature_c"]
    rising = [d for d in deltas if d["delta"] is not None and d["delta"] > 0]
    peak = max(rising, key=lambda d: d["delta"]) if rising else None
    return {
        "against": {"start": reference["start"], "end": reference["end"]},
        "mean_delta": round(value - base, 4) if None not in (base, value) else None,
        "mean_delta_pct": (
            round(100 * (value - base) / base, 1)
            if None not in (base, value) and base >= RELATIVE_CHANGE_FLOOR else None
        ),
        "temperature_delta_c": round(t1 - t0, 2) if None not in (t0, t1) else None,
        "months": deltas,
        "months_rising": len(rising),
        "largest_rise_month": peak["month"] if peak else None,
    }


def build_outlook(qs, windows):
    """The windows in time order, each with its numbers and its change against the recent past."""
    out, reference = [], None
    for key in KEYS:
        window = windows.get(key)
        if window is None:
            continue
        summary = window_summary(qs, *window)
        summary.update({"key": key, "label": LABELS[key], "spread": annual_spread(qs, *window)})
        if key == "recent":
            reference = summary
            summary["change"] = None
        else:
            summary["change"] = change_against(reference, summary) if reference else None
        out.append(summary)
    return out
