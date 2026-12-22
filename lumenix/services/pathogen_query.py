import logging
import re
import time

import requests
from datetime import date, datetime, timedelta

from django.db import transaction
from django.utils import timezone

from django.conf import settings

from lumenix.models import PathogenConcentrationRecord, PathogenQuerySpec


def curve_auc(curve, t_eval_hours, y0=None):
    """
    Left Riemann sum of max(0, y(t) - y0) up to t_eval_hours - the WP4 FSKX
    growth-potential index, applied to the API's [[t_hours, y], ...] curve.
    Lives here (not in services.growth_potential, which re-exports it) so the
    sync has no import cycle.
    """
    if not curve or len(curve) < 2:
        return None
    base = curve[0][1] if y0 is None else y0
    total = 0.0
    for (t1, y1), (t2, _y2) in zip(curve, curve[1:]):
        if t1 >= t_eval_hours:
            break
        total += max(0.0, y1 - base) * (min(t2, t_eval_hours) - t1)
    return total

def identifier_variants(value):
    """
    Every spelling of a crop/hazard identifier we might hold.

    The vocabulary gives hyphenated identifiers ("listeria-monocytogenes"), but
    query specs carry the source API's spaced form ("listeria monocytogenes")
    and their records inherit it, so an exact match finds nothing and the page
    reports no data for a region the admin clearly shows. Matching all three
    separators keeps a lookup working whichever spelling reached the table.
    """
    raw = (value or "").strip()
    if not raw:
        return []
    base = re.sub(r"[\s_-]+", "-", raw)
    return sorted({raw, base, base.replace("-", " "), base.replace("-", "_")})


URL = settings.SCIO_PATHOGEN_QUERY_URL
DEFAULT_CHUNK_DAYS = max(1, int(getattr(settings, "SCIO_PATHOGEN_SYNC_CHUNK_DAYS", 7)))
REQUEST_DELAY_SECONDS = max(0.0, float(getattr(settings, "SCIO_PATHOGEN_SYNC_REQUEST_DELAY_SECONDS", 2)))
MAX_RETRIES_PER_CHUNK = max(0, int(getattr(settings, "SCIO_PATHOGEN_SYNC_CHUNK_MAX_RETRIES", 2)))
MAX_CONSECUTIVE_FAILURES = max(1, int(getattr(settings, "SCIO_PATHOGEN_SYNC_MAX_CONSECUTIVE_FAILURES", 5)))
# Re-fetch chunks already fully stored locally. Off by default: a retry after an
# upstream outage should only request the ranges it is actually missing. Turn on
# to refresh values that may have changed at the source.
REFETCH_COMPLETE_CHUNKS = str(
    getattr(settings, "SCIO_PATHOGEN_SYNC_REFETCH_COMPLETE_CHUNKS", "false")
).strip().lower() in ("1", "true", "yes")
logger = logging.getLogger(__name__)


def _is_missing_model_error(exc) -> bool:
    """A 400 from the source API means the plant/pathogen pair has no model.

    That's permanent and independent of the date range, so retrying the chunk
    or trying other chunks is pointless — the whole spec should be abandoned.
    """
    response = getattr(exc, "response", None)
    return bool(response is not None and getattr(response, "status_code", None) == 400)


def _api_error_detail(response):
    if response is None:
        return ""
    try:
        data = response.json()
    except ValueError:
        return response.text.strip()

    if isinstance(data, dict):
        for key in ("error", "message", "detail"):
            value = data.get(key)
            if value:
                return str(value)
        return str(data)
    return str(data)


def _t_eval_hours(spec):
    """The pair's calibrated evaluation window, or the project default."""
    from lumenix.models import GrowthPotentialLookup
    from lumenix.services.growth_potential import DEFAULT_T_EVAL_HOURS

    lookup = (
        GrowthPotentialLookup.active_objects
        .filter(plant=spec.plant, pathogen=spec.pathogen)
        .values_list("t_eval_hours", flat=True)
        .first()
    )
    return lookup or DEFAULT_T_EVAL_HOURS


def fetch_pathogen_concentration(payload: dict) -> dict:
    response = requests.post(
        URL,
        json=payload,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        timeout=120,
    )
    if not response.ok:
        detail = _api_error_detail(response)
        message = f"Pathogen concentration API failed ({response.status_code})"
        if detail:
            message = f"{message}: {detail}"
        raise requests.HTTPError(message, response=response)
    return response.json()


def normalize_pathogen_response(data: dict) -> dict:
    request_meta = data.get("request") or {}
    provenance = data.get("provenance") or {}
    rows = []

    for item in data.get("results") or []:
        outcome = item.get("outcome") or []
        final_pair = outcome[-1] if outcome else [None, None]
        pathogen_model_value = final_pair[1] if len(final_pair) > 1 else None

        date_value = (item.get("time") or item.get("period") or "")[:10]
        rows.append(
            {
                "date": date_value,
                "crop": request_meta.get("plant") or "",
                "pathogen": request_meta.get("pathogen") or "",
                "pathogen_model_value": pathogen_model_value,
                "pathogen_model_unit": "model output",
                "temperature_c": item.get("variable"),
                "humidity_pct": None,
                "event": "none",
                "source": "scio_api",
                "nuts_code": item.get("nuts_code") or request_meta.get("nutsCode") or "",
                "time": item.get("time"),
                "period": item.get("period"),
                "outcome": outcome,
            }
        )

    return {
        "request": request_meta,
        "provenance": provenance,
        "rows": rows,
    }


def _parse_observed_on(item: dict) -> date | None:
    raw = (item.get("time") or item.get("period") or "").strip()
    if not raw:
        return None

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m"):
        try:
            dt = datetime.strptime(raw, fmt)
            if fmt == "%Y-%m":
                dt = dt.replace(day=1)
            return dt.date()
        except ValueError:
            continue
    return None


def _chunk_date_range(start_date: date, end_date: date, chunk_days: int = DEFAULT_CHUNK_DAYS) -> list[tuple[date, date]]:
    chunks = []
    chunk_start = start_date
    while chunk_start <= end_date:
        chunk_end = min(chunk_start + timedelta(days=chunk_days - 1), end_date)
        chunks.append((chunk_start, chunk_end))
        chunk_start = chunk_end + timedelta(days=1)
    return chunks


def sync_pathogen_query_spec(spec: PathogenQuerySpec) -> dict:
    created = updated = unchanged = fetched = 0
    seen_dates = set()
    failed_ranges = []
    successful_chunks = 0
    consecutive_failures = 0
    model_missing = False
    chunks = _chunk_date_range(spec.start_date, spec.end_date)
    logger.info(
        "Starting pathogen sync for spec=%s name=%s chunks=%s range=%s..%s",
        spec.pk,
        spec.name,
        len(chunks),
        spec.start_date,
        spec.end_date,
    )
    skipped_chunks = 0
    for index, (chunk_start, chunk_end) in enumerate(chunks):
        if not REFETCH_COMPLETE_CHUNKS:
            expected_days = (chunk_end - chunk_start).days + 1
            already = PathogenConcentrationRecord.objects.filter(
                plant=spec.plant,
                pathogen=spec.pathogen,
                nuts_code=spec.nuts_code,
                observed_on__gte=chunk_start,
                observed_on__lte=chunk_end,
            ).count()
            if already >= expected_days:
                successful_chunks += 1
                consecutive_failures = 0
                skipped_chunks += 1
                logger.info(
                    "Pathogen sync chunk skip spec=%s chunk=%s/%s range=%s..%s "
                    "(already have %s/%s days)",
                    spec.pk, index + 1, len(chunks),
                    chunk_start, chunk_end, already, expected_days,
                )
                continue
        payload = {
            "plant": spec.plant,
            "pathogen": spec.pathogen,
            "nutsCode": spec.nuts_code,
            "startDate": chunk_start.isoformat(),
            "endDate": chunk_end.isoformat(),
            "timeScale": "daily",
        }
        logger.info(
            "Pathogen sync chunk start spec=%s chunk=%s/%s range=%s..%s",
            spec.pk,
            index + 1,
            len(chunks),
            chunk_start,
            chunk_end,
        )
        raw = None
        last_exc = None
        for attempt in range(MAX_RETRIES_PER_CHUNK + 1):
            try:
                raw = fetch_pathogen_concentration(payload)
                last_exc = None
                break
            except requests.RequestException as exc:
                last_exc = exc
                if _is_missing_model_error(exc):
                    break  # permanent: no model for this plant/pathogen — retrying won't help
                if attempt < MAX_RETRIES_PER_CHUNK:
                    sleep_seconds = REQUEST_DELAY_SECONDS * (attempt + 1)
                    logger.warning(
                        "Pathogen sync chunk retry %s/%s for spec=%s range=%s..%s after error: %s",
                        attempt + 1,
                        MAX_RETRIES_PER_CHUNK,
                        spec.pk,
                        chunk_start,
                        chunk_end,
                        exc,
                    )
                    if sleep_seconds > 0:
                        time.sleep(sleep_seconds)
        if raw is None:
            if _is_missing_model_error(last_exc):
                model_missing = True
                logger.warning(
                    "Pathogen sync: no model for spec=%s plant=%s pathogen=%s — aborting spec "
                    "(will be deactivated). Source API said: %s",
                    spec.pk,
                    spec.plant,
                    spec.pathogen,
                    _api_error_detail(getattr(last_exc, "response", None)),
                )
                break
            failed_ranges.append(
                {
                    "startDate": chunk_start.isoformat(),
                    "endDate": chunk_end.isoformat(),
                    "error": str(last_exc),
                }
            )
            logger.warning(
                "Pathogen sync chunk failed for spec=%s range=%s..%s: %s",
                spec.pk,
                chunk_start,
                chunk_end,
                last_exc,
            )
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                logger.warning(
                    "Stopping pathogen sync early for spec=%s after %s consecutive failed chunks.",
                    spec.pk,
                    consecutive_failures,
                )
                break
            if REQUEST_DELAY_SECONDS > 0 and index < len(chunks) - 1:
                time.sleep(REQUEST_DELAY_SECONDS)
            continue

        request_meta = raw.get("request") or payload
        provenance = raw.get("provenance") or {}
        chunk_results = raw.get("results") or []
        fetched += len(chunk_results)
        successful_chunks += 1
        consecutive_failures = 0
        chunk_created = chunk_updated = chunk_unchanged = 0

        with transaction.atomic():
            for item in chunk_results:
                observed_on = _parse_observed_on(item)
                if not observed_on:
                    continue

                seen_dates.add(observed_on)
                outcome = item.get("outcome") or []
                final_pair = outcome[-1] if outcome else [None, None]
                pathogen_model_value = final_pair[1] if len(final_pair) > 1 else None

                defaults = {
                    "source_time": (item.get("time") or "").strip(),
                    "source_period": (item.get("period") or "").strip(),
                    "pathogen_model_value": pathogen_model_value,
                    # Exact, from the curve in hand; the backfill only covers
                    # rows synced before this field existed.
                    "growth_potential_auc": curve_auc(outcome, _t_eval_hours(spec)),
                    "temperature_c": item.get("variable"),
                    "provenance_model_id": provenance.get("model_id") or "",
                    "provenance_model_title": provenance.get("model_title") or "",
                    "provenance_variable_name": provenance.get("variable_name") or "",
                    "provenance_fetched_at_ms": provenance.get("fetched_at"),
                    "status": 1,
                    "deleted_at": None,
                }

                obj, was_created = PathogenConcentrationRecord.objects.select_for_update().get_or_create(
                    plant=request_meta.get("plant") or spec.plant,
                    pathogen=request_meta.get("pathogen") or spec.pathogen,
                    nuts_code=item.get("nuts_code") or request_meta.get("nutsCode") or spec.nuts_code,
                    observed_on=observed_on,
                    defaults=defaults,
                )
                if was_created:
                    created += 1
                    chunk_created += 1
                    continue

                changed = any(getattr(obj, field) != value for field, value in defaults.items())
                if changed:
                    for field, value in defaults.items():
                        setattr(obj, field, value)
                    obj.save(update_fields=[*defaults.keys(), "updated_at"])
                    updated += 1
                    chunk_updated += 1
                else:
                    unchanged += 1
                    chunk_unchanged += 1

        logger.info(
            "Pathogen sync chunk success spec=%s chunk=%s/%s range=%s..%s fetched=%s created=%s updated=%s unchanged=%s",
            spec.pk,
            index + 1,
            len(chunks),
            chunk_start,
            chunk_end,
            len(chunk_results),
            chunk_created,
            chunk_updated,
            chunk_unchanged,
        )

        if REQUEST_DELAY_SECONDS > 0 and index < len(chunks) - 1:
            time.sleep(REQUEST_DELAY_SECONDS)

    if successful_chunks and not failed_ranges and not model_missing:
        # update(), not save(): the spec may have been deleted while this ran,
        # and a save() on a missing row raises and ends the whole batch.
        now = timezone.now()
        PathogenQuerySpec.objects.filter(pk=spec.pk).update(last_synced_at=now, updated_at=now)
        spec.last_synced_at = now

    summary = {
        "created": created,
        "updated": updated,
        "unchanged": unchanged,
        "fetched": fetched,
        "successful_chunks": successful_chunks,
        "skipped_chunks": skipped_chunks,
        "failed_chunks": len(failed_ranges),
        "failed_ranges": failed_ranges,
        "model_missing": model_missing,
    }
    logger.info(
        "Finished pathogen sync for spec=%s name=%s fetched=%s created=%s updated=%s unchanged=%s successful_chunks=%s failed_chunks=%s",
        spec.pk,
        spec.name,
        fetched,
        created,
        updated,
        unchanged,
        successful_chunks,
        len(failed_ranges),
    )
    return summary
