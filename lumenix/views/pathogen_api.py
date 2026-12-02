import json
from datetime import datetime
from functools import wraps

from django.db.models import Avg, Count, Max, Min
from django.db.models.functions import TruncMonth, TruncQuarter, TruncWeek, TruncYear
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_POST

from lumenix.models import PathogenConcentrationRecord
from lumenix.services.pathogen_query import identifier_variants


def _login_required_json(view):
    """
    Gate a JSON endpoint on an authenticated session.

    Deliberately not Django's @login_required, which answers an unauthenticated
    request with a 302 to the login page: fetch() follows that redirect and the
    caller then sees a successful 200 carrying HTML. A 403 with a JSON body
    fails loudly instead.

    Note that CSRF protection is not a substitute for this. It stops a third
    party site from making a victim's browser post here; it does nothing about
    a scripted caller, which can read a token from the public login page and
    send it back. Both of these endpoints served real data to such a caller
    until this decorator was added.
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Authentication required."}, status=403)
        return view(request, *args, **kwargs)

    return wrapper


# The five values the chart's scale selector offers (templates/lumenix/charts/
# risk/toxin_over_time.html). "daily" returns the stored rows untouched; the
# rest are averaged per bucket in the database.
#
# This is the point of the timeScale parameter, which was required and then
# ignored until 2026-12: every request got daily rows, so a full 1971-2095
# range shipped ~45,000 rows (~15 MB, measured at 3.74s avg / 9.08s p95 in the
# workshop load test). The same range monthly is ~1,500 rows.
_TRUNC_FOR_SCALE = {
    "daily": None,
    "weekly": TruncWeek,
    "monthly": TruncMonth,
    "quarterly": TruncQuarter,
    "yearly": TruncYear,
}


def _parse_request_date(value: str):
    raw = (value or "").strip()
    if not raw:
        return None

    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _resolve_pathogen_queryset(plant, pathogen, nuts_code, start_date=None, end_date=None):
    base_qs = PathogenConcentrationRecord.active_objects.filter(
        plant__in=identifier_variants(plant),
        pathogen__in=identifier_variants(pathogen),
    )
    if start_date:
        base_qs = base_qs.filter(observed_on__gte=start_date)
    if end_date:
        base_qs = base_qs.filter(observed_on__lte=end_date)

    resolved_nuts_code = nuts_code
    qs = base_qs.filter(nuts_code=nuts_code).order_by("observed_on")
    if qs.exists():
        return qs, resolved_nuts_code

    prefix_codes = list(
        base_qs.filter(nuts_code__startswith=nuts_code)
        .values_list("nuts_code", flat=True)
        .distinct()[:2]
    )
    if len(prefix_codes) == 1:
        resolved_nuts_code = prefix_codes[0]
        return base_qs.filter(nuts_code=resolved_nuts_code).order_by("observed_on"), resolved_nuts_code

    return base_qs.none(), resolved_nuts_code


def _models_for_queryset(qs):
    """Distinct source models behind the records, joined to the ScioModel catalogue by UUID when possible."""
    from lumenix.models import ScioModel

    pairs = (
        qs.exclude(provenance_model_id="", provenance_model_title="")
        .order_by()  # drop the default ordering so DISTINCT applies to the two columns only
        .values_list("provenance_model_id", "provenance_model_title")
        .distinct()
    )
    models, seen = [], set()
    for model_id, title in pairs:
        if (model_id, title) in seen:
            continue
        seen.add((model_id, title))
        uuid = (model_id or "").rstrip("/").split("/")[-1]
        catalogue = ScioModel.objects.filter(external_id=uuid).first() if uuid else None
        models.append(
            {
                "id": model_id,
                "uuid": uuid,
                "title": title,
                "name": (catalogue.name if catalogue else "") or title or uuid,
                "source_url": catalogue.source_url if catalogue else "",
            }
        )
    return models


def _round(value, places):
    return None if value is None else round(value, places)


def _bucket_label(bucket_date, time_scale):
    """Match the labels the client-side aggregator produces, so both agree."""
    if time_scale == "weekly":
        return f"Week of {bucket_date.isoformat()}"
    if time_scale == "monthly":
        return bucket_date.strftime("%Y-%m")
    if time_scale == "quarterly":
        return f"{bucket_date.year}-Q{(bucket_date.month - 1) // 3 + 1}"
    if time_scale == "yearly":
        return str(bucket_date.year)
    return bucket_date.isoformat()


def _daily_row(record):
    return {
        "date": record.observed_on.isoformat(),
        "crop": record.plant,
        "pathogen": record.pathogen,
        "pathogen_model_value": record.pathogen_model_value,
        "pathogen_model_unit": "model output",
        "temperature_c": record.temperature_c,
        "humidity_pct": None,
        "event": "none",
        "source": "scio_db",
        "nuts_code": record.nuts_code,
        "time": record.source_time,
        "period": record.source_period,
        # NOTE: record.outcome (a ~4 KB nested array per row) is intentionally
        # omitted. The chart plots the final model value, and including the
        # curve inflated the response ~14x (21 MB vs 1.5 MB for a multi-year
        # daily range), which stalled the chart loading overlay.
    }


def _aggregated_rows(qs, time_scale, first, resolved_nuts_code):
    """Mean per bucket, computed in the database rather than over fetched rows."""
    trunc = _TRUNC_FOR_SCALE[time_scale]
    buckets = (
        # order_by() first: PathogenConcentrationRecord.Meta.ordering and the
        # explicit observed_on ordering would both be joined into the GROUP BY,
        # giving one "bucket" per day. Same trap as .values().distinct().
        qs.order_by()
        .annotate(bucket=trunc("observed_on"))
        .values("bucket")
        .annotate(
            mean_value=Avg("pathogen_model_value"),
            mean_temperature=Avg("temperature_c"),
            days=Count("id"),
        )
        .order_by("bucket")
    )

    rows = []
    for bucket in buckets:
        label = _bucket_label(bucket["bucket"], time_scale)
        rows.append(
            {
                "date": bucket["bucket"].isoformat(),
                "display_label": label,
                "crop": first.plant,
                "pathogen": first.pathogen,
                # Rounded because the raw means serialise as full float noise
                # (3.3333333333333335), which is most of the payload at this size.
                "pathogen_model_value": _round(bucket["mean_value"], 4),
                "pathogen_model_unit": "model output",
                "temperature_c": _round(bucket["mean_temperature"], 2),
                "humidity_pct": None,
                "event": "none",
                "source": "scio_db",
                "nuts_code": resolved_nuts_code,
                "time": None,
                "period": label,
                "source_scale": time_scale,
                "days": bucket["days"],
            }
        )
    return rows


@_login_required_json
@require_GET
def pathogen_concentration_meta(request):
    plant = (request.GET.get("plant") or "").strip()
    pathogen = (request.GET.get("pathogen") or "").strip()
    nuts_code = (request.GET.get("nutsCode") or "").strip()

    missing = [
        key for key, value in {"plant": plant, "pathogen": pathogen, "nutsCode": nuts_code}.items() if not value
    ]
    if missing:
        return JsonResponse({"error": f"Missing required fields: {', '.join(missing)}"}, status=400)

    qs, resolved_nuts_code = _resolve_pathogen_queryset(plant, pathogen, nuts_code)
    aggregates = qs.aggregate(available_start_date=Min("observed_on"), available_end_date=Max("observed_on"))

    if not aggregates["available_start_date"] or not aggregates["available_end_date"]:
        return JsonResponse({"error": "No synced pathogen metadata found for this query."}, status=404)

    return JsonResponse(
        {
            "plant": plant,
            "pathogen": pathogen,
            "nutsCode": nuts_code,
            "resolved_nuts_code": resolved_nuts_code,
            "available_start_date": aggregates["available_start_date"].isoformat(),
            "available_end_date": aggregates["available_end_date"].isoformat(),
            "time_scales": list(_TRUNC_FOR_SCALE),
            "models": _models_for_queryset(qs),
        }
    )


@_login_required_json
@require_POST
def pathogen_concentration_query(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    required = ["plant", "pathogen", "nutsCode", "startDate", "endDate", "timeScale"]
    missing = [key for key in required if not payload.get(key)]
    if missing:
        return JsonResponse({"error": f"Missing required fields: {', '.join(missing)}"}, status=400)

    time_scale = str(payload["timeScale"]).strip().lower()
    if time_scale not in _TRUNC_FOR_SCALE:
        return JsonResponse(
            {"error": f"Invalid timeScale. Use one of: {', '.join(_TRUNC_FOR_SCALE)}."},
            status=400,
        )

    start_date = _parse_request_date(payload["startDate"])
    end_date = _parse_request_date(payload["endDate"])
    if not start_date or not end_date:
        return JsonResponse({"error": "Invalid startDate or endDate. Use YYYY-MM-DD or DD/MM/YYYY."}, status=400)

    qs, resolved_nuts_code = _resolve_pathogen_queryset(
        payload["plant"],
        payload["pathogen"],
        payload["nutsCode"],
        start_date=start_date,
        end_date=end_date,
    )

    if time_scale == "daily":
        records = list(qs)
        if not records:
            return JsonResponse({"error": "No synced pathogen data found for this query."}, status=404)
        first = records[0]
        rows = [_daily_row(record) for record in records]
    else:
        # Never materialise the daily rows on this path: aggregating them in the
        # database is the whole saving.
        first = qs.first()
        if first is None:
            return JsonResponse({"error": "No synced pathogen data found for this query."}, status=404)
        rows = _aggregated_rows(qs, time_scale, first, resolved_nuts_code)

    return JsonResponse(
        {
            "request": payload,
            "resolved_nuts_code": resolved_nuts_code,
            "time_scale": time_scale,
            "row_count": len(rows),
            "provenance": {
                "model_id": first.provenance_model_id,
                "model_title": first.provenance_model_title,
                "variable_name": first.provenance_variable_name,
                "fetched_at": first.provenance_fetched_at_ms,
            },
            "rows": rows,
        }
    )
