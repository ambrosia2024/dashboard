# lumenix/services/pathogen_delete.py
"""
Deleting pathogen records and query specs: shared by the admin pages and by
the background tasks that take over when a delete is too large for one request.

Every record delete first clears last_synced_at on the specs it overlaps, so
the scheduled sync refetches the gap unless the admin parks them.
"""

from datetime import date

from django.db import transaction
from django.db.models import Max, Min
from django.utils import timezone

from lumenix.models import PathogenConcentrationRecord, PathogenQuerySpec

# Above this many records a delete is handed to Celery. One request holding a
# lock on the table for minutes times out at the proxy while the delete runs on,
# and the admin is left guessing whether it happened.
MAX_INLINE_DELETE = 200_000


def _as_date(value):
    return date.fromisoformat(value) if isinstance(value, str) else value


def filter_records(*, plant="", pathogen="", nuts_code="", start_date=None, end_date=None):
    queryset = PathogenConcentrationRecord.objects.all()
    if plant:
        queryset = queryset.filter(plant=plant)
    if pathogen:
        queryset = queryset.filter(pathogen=pathogen)
    if nuts_code:
        queryset = queryset.filter(nuts_code=nuts_code)
    if start_date:
        queryset = queryset.filter(observed_on__gte=_as_date(start_date))
    if end_date:
        queryset = queryset.filter(observed_on__lte=_as_date(end_date))
    return queryset


def filter_specs(*, plant="", pathogen="", nuts_code="", start_date=None, end_date=None, within=True):
    """
    Specs matching the scope. With dates, ``within=True`` keeps only specs whose
    whole range lies inside them (what a delete may remove: deleting a 1971-2095
    spec because one year of its records goes would orphan the other 124 years);
    ``within=False`` keeps any spec that overlaps the dates.
    """
    queryset = PathogenQuerySpec.objects.all()
    if plant:
        queryset = queryset.filter(plant=plant)
    if pathogen:
        queryset = queryset.filter(pathogen=pathogen)
    if nuts_code:
        queryset = queryset.filter(nuts_code=nuts_code)
    start_date, end_date = _as_date(start_date), _as_date(end_date)
    if within:
        if start_date:
            queryset = queryset.filter(start_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(end_date__lte=end_date)
    else:
        if start_date:
            queryset = queryset.filter(end_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(start_date__lte=end_date)
    return queryset


def mark_specs_unsynced(record_qs, exclude_pk=None):
    """
    Clear ``last_synced_at`` on every spec whose scope overlaps the records in
    ``record_qs``. Call it *before* deleting those records: the scheduled sync
    only looks at specs with no ``last_synced_at``, so without this a spec
    whose rows were deleted keeps reading "Synced" and the gap is never
    refetched. Returns how many specs were reset.
    """
    scopes = (
        record_qs.order_by()
        .values("plant", "pathogen", "nuts_code")
        .annotate(first=Min("observed_on"), last=Max("observed_on"))
    )
    reset = 0
    now = timezone.now()
    for scope in scopes:
        specs = PathogenQuerySpec.objects.filter(
            plant=scope["plant"],
            pathogen=scope["pathogen"],
            nuts_code=scope["nuts_code"],
            start_date__lte=scope["last"],
            end_date__gte=scope["first"],
            last_synced_at__isnull=False,
        )
        if exclude_pk is not None:
            specs = specs.exclude(pk=exclude_pk)
        reset += specs.update(last_synced_at=None, updated_at=now)
    return reset


def delete_records(record_qs):
    """Delete the records one region at a time, so no transaction holds the whole table. Returns (deleted, specs reset)."""
    deleted = reset = 0
    regions = list(record_qs.order_by().values_list("nuts_code", flat=True).distinct())
    for code in regions:
        region_rows = record_qs.filter(nuts_code=code)
        with transaction.atomic():
            reset += mark_specs_unsynced(region_rows)
            deleted += region_rows.delete()[0]
    return deleted, reset


def delete_scope(scope, target):
    """
    The bulk-delete page's work: ``scope`` is the filter dict (dates as dates or
    ISO strings, so it travels through Celery), ``target`` one of records /
    specs / both. Returns {"records", "specs", "reset"}.
    """
    totals = {"records": 0, "specs": 0, "reset": 0}
    if target in ("records", "both"):
        totals["records"], totals["reset"] = delete_records(filter_records(**scope))
    if target in ("specs", "both"):
        totals["specs"] = filter_specs(**scope, within=True).delete()[0]
    return totals


def delete_specs_with_records(spec_ids):
    """Delete each spec with the records in its scope, one transaction per spec. Returns {"specs", "records", "reset"}."""
    totals = {"specs": 0, "records": 0, "reset": 0}
    for spec in PathogenQuerySpec.objects.filter(pk__in=spec_ids).order_by("pk"):
        records = PathogenConcentrationRecord.objects.filter(
            plant=spec.plant,
            pathogen=spec.pathogen,
            nuts_code=spec.nuts_code,
            observed_on__gte=spec.start_date,
            observed_on__lte=spec.end_date,
        )
        # One transaction per spec, not per batch, to keep locks short: a dropped
        # connection must not leave a spec whose records are gone.
        with transaction.atomic():
            totals["reset"] += mark_specs_unsynced(records, exclude_pk=spec.pk)
            totals["records"] += records.delete()[0]
            spec.delete()
        totals["specs"] += 1
    return totals
