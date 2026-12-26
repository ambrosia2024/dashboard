# lumenix/views/assessment.py
"""
V2 design 03 — "Describe your situation".

One confirmed context (name, purpose, resolved region, crop, hazard, period,
resolution) is validated server-side, checked against the synced pathogen data,
optionally saved as a named SavedSituation, and then handed to the existing
chart pages. The browser stores the same context in localStorage (see the
page script) because the current chart pages read it from there.
"""

import re
import time
from datetime import date
from urllib.parse import urlencode, urlparse

import csv

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.db import transaction
from django.db.models import Max, Min
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language
from django.views import View
from django.views.generic import TemplateView

from lumenix.models import (
    AssessmentRun, NutsRegion, PathogenConcept, PathogenQuerySpec, PlantConcept, SavedSituation, UserEvent,
)
from lumenix.services.events import log_event
from lumenix.services import outlook
from lumenix.services.assessment import (
    SNAPSHOT_SCHEMA, TEMPERATURE_SEAM_YEAR, aggregate_series, build_snapshot, crosses_seam, geographic_means,
    month_deltas, regional_change, seasonal_matrix, variability, window_summary,
)
from lumenix.services.pathogen_query import identifier_variants
from lumenix.views.pathogen_api import _models_for_queryset, _resolve_pathogen_queryset

# Input rules (server-side; the browser hints are a convenience only).
NAME_MIN, NAME_MAX = 2, 120
NAME_RE = re.compile(r"^[\w .,'’\-()/&·]+$", re.UNICODE)      # letters, digits, spaces, light punctuation
NUTS2_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{1,2}$")               # e.g. NL42, FRY1, ITC4
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
DATE_MIN, DATE_MAX = date(1900, 1, 1), date(2100, 12, 31)


def _clean_text(value, max_len):
    """Strip control characters and surrounding whitespace, cap the length."""
    return CONTROL_RE.sub("", (value or "")).strip()[:max_len]


def concept_identifier(concept):
    """SCiO API identifier for a vocabulary concept: the tail of its URI (same rule as the admin)."""
    parsed = urlparse(concept.uri or "")
    fragment = (parsed.fragment or "").rstrip("/")
    source = fragment or parsed.path
    tail = source.rstrip("/").split("/")[-1]
    return tail or concept.uri


def _label(concept, lang):
    payload = concept.pref_label or {}
    return payload.get(lang) or payload.get("en") or next(iter(payload.values()), "")


def _parse_date(value):
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _parse_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_id(value):
    """A primary key from the form; 0, which matches no row, for anything else."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class AssessmentCreateView(LoginRequiredMixin, TemplateView):
    template_name = "lumenix/assessment_new.html"

    # ---- context ---------------------------------------------------------

    def _choices(self):
        lang = get_language() or "en"
        crops = PlantConcept.objects.filter(ambrosia_supported=True).order_by("id")
        hazards = PathogenConcept.objects.filter(ambrosia_supported=True).order_by("id")
        return (
            [{"id": c.id, "label": _label(c, lang), "identifier": concept_identifier(c)} for c in crops],
            [{"id": h.id, "label": _label(h, lang), "identifier": concept_identifier(h)} for h in hazards],
        )

    def _initial(self):
        """Prefill from POST (re-render), a ?situation=<id> to reuse, or the last used saved situation."""
        if self.request.method == "POST":
            return {k: v for k, v in self.request.POST.items()}

        rid = self.request.GET.get("run")
        if rid and rid.isdigit():
            run = AssessmentRun.active_objects.filter(user=self.request.user, pk=int(rid)).first()
            if run:
                return {
                    "name": f"{run.name} (copy)"[:120],
                    "purpose": run.purpose,
                    "location": run.location_label,
                    "latitude": run.latitude if run.latitude is not None else "",
                    "longitude": run.longitude if run.longitude is not None else "",
                    "nuts2_code": run.nuts2_code,
                    "nuts2_name": run.nuts2_name,
                    "crop": run.crop_id or "",
                    "hazard": run.hazard_id or "",
                    "start_date": run.start_date.isoformat(),
                    "end_date": run.end_date.isoformat(),
                    "resolution": run.resolution,
                    "model_uuid": run.model_uuid,
                    "model_name": run.model_name,
                }

        situation = None
        sid = self.request.GET.get("situation")
        qs = SavedSituation.active_objects.filter(user=self.request.user)
        if sid and sid.isdigit():
            situation = qs.filter(pk=int(sid)).first()
        reopened = situation is not None  # False too for a link to a deleted situation
        if situation is None:
            situation = qs.first()

        if situation is None:
            return {"purpose": SavedSituation.Purpose.ASSESS, "resolution": SavedSituation.Resolution.MONTHLY}

        return {
            "name": situation.name,
            "purpose": situation.purpose,
            "location": situation.location_label,
            "latitude": situation.latitude if situation.latitude is not None else "",
            "longitude": situation.longitude if situation.longitude is not None else "",
            "nuts2_code": situation.nuts2_code,
            "nuts2_name": situation.nuts2_name,
            "crop": situation.crop_id or "",
            "hazard": situation.hazard_id or "",
            "start_date": situation.start_date.isoformat(),
            "end_date": situation.end_date.isoformat(),
            "resolution": situation.resolution,
            "model_uuid": situation.model_uuid,
            "model_name": situation.model_name,
            # Only an explicitly reopened situation (?situation=<id>, "Use
            # settings") is edited in place. A form merely prefilled from the
            # last-used one must save as a new situation, or ticking "Save"
            # silently overwrites the previous one under a new name.
            "situation_id": situation.id if reopened else "",
            "save": "on" if reopened else "",
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        crops, hazards = self._choices()
        # Only the first render counts as "reached the form"; a rejected submit
        # re-renders through here and is recorded as submit_rejected instead.
        if self.request.method == "GET":
            log_event(
                self.request,
                UserEvent.Event.FORM_OPENED,
                prefill_from_situation=bool(self.request.GET.get("situation")),
            )
        ctx.update({
            "form": self._initial(),
            "errors": kwargs.get("errors", {}),
            "availability": kwargs.get("availability"),
            "crops": crops,
            "hazards": hazards,
            "purposes": SavedSituation.Purpose.choices,
            "resolutions": SavedSituation.Resolution.choices,
            "saved_situations": SavedSituation.active_objects.filter(user=self.request.user)[:10],
        })
        return ctx

    # ---- submit ----------------------------------------------------------

    def _rejected(self, errors):
        """Re-render the form with errors, recording which fields blocked the user."""
        log_event(self.request, UserEvent.Event.SUBMIT_REJECTED, fields=sorted(errors))
        return self.render_to_response(self.get_context_data(errors=errors))

    def post(self, request, *args, **kwargs):
        data = request.POST
        errors = {}

        name = _clean_text(data.get("name"), NAME_MAX)
        if len(name) < NAME_MIN:
            errors["name"] = "Enter a situation name (at least 2 characters)."
        elif not NAME_RE.match(name):
            errors["name"] = "Use letters, numbers, spaces and simple punctuation only."

        purpose = data.get("purpose") or ""
        if purpose not in SavedSituation.Purpose.values:
            errors["purpose"] = "Choose a purpose."
        elif purpose != SavedSituation.Purpose.ASSESS:
            errors["purpose"] = "Only \"Assess my situation\" is available at the moment."

        location = _clean_text(data.get("location"), 255)
        nuts2_code = _clean_text(data.get("nuts2_code"), 16).upper()
        nuts2_name = _clean_text(data.get("nuts2_name"), 255)
        lat, lon = _parse_float(data.get("latitude")), _parse_float(data.get("longitude"))
        if lat is not None and not -90 <= lat <= 90:
            lat = None
        if lon is not None and not -180 <= lon <= 180:
            lon = None
        if not nuts2_code:
            errors["location"] = "Choose a location so the supported region (NUTS2) can be resolved."
        elif not NUTS2_RE.match(nuts2_code):
            errors["location"] = "The resolved region code is not valid. Search for the location again."
        elif NutsRegion.objects.filter(status=1, level=2).exists() and not NutsRegion.objects.filter(
            status=1, level=2, notation=nuts2_code
        ).exists():
            errors["location"] = "The resolved region is not a known NUTS2 region. Search for the location again."

        crop = PlantConcept.objects.filter(pk=_parse_id(data.get("crop")), ambrosia_supported=True).first()
        hazard = PathogenConcept.objects.filter(pk=_parse_id(data.get("hazard")), ambrosia_supported=True).first()
        if not crop:
            errors["crop"] = "Choose a crop."
        if not hazard:
            errors["hazard"] = "Choose a hazard."

        start, end = _parse_date(data.get("start_date")), _parse_date(data.get("end_date"))
        if not start:
            errors["start_date"] = "Enter a start date."
        if not end:
            errors["end_date"] = "Enter an end date."
        if start and end and end < start:
            errors["end_date"] = "End date must be on or after start date."
        for key, value in (("start_date", start), ("end_date", end)):
            if value and not DATE_MIN <= value <= DATE_MAX:
                errors[key] = "Enter a date between 1900 and 2100."

        resolution = data.get("resolution") or ""
        if resolution not in SavedSituation.Resolution.values:
            errors["resolution"] = "Choose a resolution."

        model_uuid = _clean_text(data.get("model_uuid"), 64).lower()
        if model_uuid and not UUID_RE.match(model_uuid):
            errors["model"] = "The selected model is not valid."

        if errors:
            return self._rejected(errors)

        # Model / data availability for this exact combination.
        qs, resolved_code = _resolve_pathogen_queryset(concept_identifier(crop), concept_identifier(hazard), nuts2_code)
        agg = qs.aggregate(first=Min("observed_on"), last=Max("observed_on"))
        if not agg["first"]:
            errors["availability"] = (
                f"No data is available for {_label(crop, 'en')} · {_label(hazard, 'en')} in "
                f"{nuts2_name or nuts2_code}. Change the crop, hazard or location."
            )
            return self._rejected(errors)
        if end < agg["first"] or start > agg["last"]:
            errors["availability"] = (
                f"No data between {start.isoformat()} and {end.isoformat()} for this combination. "
                f"Data is available from {agg['first'].isoformat()} to {agg['last'].isoformat()}."
            )
            return self._rejected(errors)

        # The model must be one that actually produced this data; its name comes from our side, not the form.
        models = _models_for_queryset(qs)
        chosen = next((m for m in models if m["uuid"] == model_uuid), None) if model_uuid else (models[0] if models else None)
        if model_uuid and chosen is None:
            errors["model"] = "The selected model does not match this combination. Choose again."
            return self._rejected(errors)
        model_uuid, model_name = (chosen["uuid"], chosen["name"]) if chosen else ("", "")

        # Optional named save (create or update the situation being edited).
        situation = None
        if data.get("save") == "on":
            sid = data.get("situation_id") or ""
            if sid.isdigit():
                situation = SavedSituation.active_objects.filter(user=request.user, pk=int(sid)).first()
            if situation is None:
                situation = SavedSituation(user=request.user)
            situation.name = name or f"{_label(crop, 'en')} · {nuts2_name or nuts2_code}"
            situation.purpose = purpose
            situation.location_label = location
            situation.latitude, situation.longitude = lat, lon
            situation.nuts2_code, situation.nuts2_name = nuts2_code, nuts2_name
            situation.crop, situation.hazard = crop, hazard
            situation.start_date, situation.end_date = start, end
            situation.resolution = resolution
            situation.model_uuid, situation.model_name = model_uuid, model_name
            situation.last_used_at = timezone.now()
            is_update = situation.pk is not None
            situation.save()
            log_event(request, UserEvent.Event.SITUATION_SAVED,
                      situation_id=situation.pk, is_update=is_update)

        # Freeze the request as a run with its outcome snapshot, then show the outcome.
        period_qs = qs.filter(observed_on__gte=start, observed_on__lte=end)
        run = AssessmentRun.objects.create(
            user=request.user,
            situation=situation if data.get("save") == "on" else None,
            name=name,
            purpose=purpose,
            location_label=location,
            latitude=lat,
            longitude=lon,
            nuts2_code=resolved_code or nuts2_code,
            nuts2_name=nuts2_name,
            crop=crop,
            hazard=hazard,
            crop_label=_label(crop, "en"),
            hazard_label=_label(hazard, "en"),
            start_date=start,
            end_date=end,
            resolution=resolution,
            model_uuid=model_uuid,
            model_name=model_name,
            run_status=AssessmentRun.Status.COMPLETED if period_qs.exists() else AssessmentRun.Status.NO_DATA,
            snapshot=build_snapshot(period_qs, resolution),
        )
        log_event(request, UserEvent.Event.RUN_CREATED, run_id=run.id,
                  crop=concept_identifier(crop), hazard=concept_identifier(hazard),
                  nuts2=run.nuts2_code, status=run.run_status, saved=situation is not None)
        return redirect("assessment-outcome", run_id=run.id)


class FutureConceptView(LoginRequiredMixin, TemplateView):
    """Placeholder for designs 06/07: labelled future concepts, not active in this build."""
    template_name = "lumenix/future_concept.html"
    concepts = {
        "guidance": {
            "title": "Guidance and monitoring",
            "text": "Situation-specific guidance, intervention effectiveness and monitoring are future concepts. "
                    "General references remain available under External Resources.",
        },
        "supply-chain": {
            "title": "Supply chain",
            "text": "Following a product through field, storage, processing, transport, distribution and retail "
                    "is a future concept. This build does not run supply-chain assessments.",
        },
    }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.concepts.get(self.kwargs.get("concept"), self.concepts["guidance"]))
        return ctx


# One sentence per chart, written for the reader's self-declared role. Plain
# language on purpose; "default" is used for Other / no role.
ROLE_HINTS = {
    "series": {
        "farmer": "Look for the months where the line climbs: those are the periods when this pathogen is favoured by the weather on your crop, so extra hygiene, irrigation water checks and harvest timing matter most then.",
        "forester": "The line shows when conditions favour the pathogen in your area; use the high periods to time inspections and handling of harvested produce.",
        "advisor": "Use the high periods as the windows to advise growers on prevention, and the band to show them how much a single month can swing.",
        "producer": "High periods are when incoming raw material from this region is most likely to carry the pathogen, so tighten intake checks and processing controls then.",
        "distributor": "High periods are when produce from this region needs the most care in cold chain and turnover; low periods carry less pressure.",
        "policy_maker": "The line shows when and how strongly this region is exposed over time; compare years to see whether the pressure is rising, which supports planning of monitoring and advice.",
        "technician": "Values are the model's daily output aggregated per period; the band is the per-period min–max of the daily values. Compare with observed data before drawing quantitative conclusions.",
        "default": "The higher the line, the more the weather in that period favours this pathogen on this crop in this region.",
    },
    "seasonal": {
        "farmer": "Dark columns are the months to be most careful every year; if the dark band is widening in later rows, the risky season is getting longer.",
        "forester": "Dark columns are the months that favour the pathogen year after year; plan inspections around them.",
        "advisor": "Use the consistent dark months to build a seasonal advice calendar, and point growers to years where the pattern shifted.",
        "producer": "Dark months are when raw material from this region carries the most pressure, so plan supplier checks and sourcing around them.",
        "distributor": "Dark months are when produce from this region needs the shortest storage and fastest turnover.",
        "policy_maker": "A dark band that widens or darkens towards the later years is the signal that the seasonal risk window is growing under climate change.",
        "technician": "Each cell is the calendar-month mean of daily model output; a widening dark band across rows indicates a lengthening high-output season.",
        "default": "Dark months are the risky months; if the dark band grows over the years, the risky season is getting longer.",
    },
    "geo": {
        "farmer": "Compare your region with your neighbours: a darker colour means the weather there favours this pathogen more than around you.",
        "forester": "Compare your area with surrounding regions to see whether local conditions are more or less favourable to the pathogen.",
        "advisor": "Use the map to see which of your clients' regions face the highest pressure, and to explain why advice can differ between regions.",
        "producer": "Darker regions are sources where incoming produce needs the most attention; lighter regions carry less pressure for this hazard.",
        "distributor": "Darker regions are where produce needs the most care in transit; use it to prioritise cold-chain attention by origin.",
        "policy_maker": "Darker regions are where this hazard is most favoured by climate; use it to target monitoring, guidance and resources.",
        "technician": "Each region's value is the period mean of its own daily model output; regions are only comparable on the model's output scale, not by production volume.",
        "default": "Darker regions are where the weather favours this pathogen more; your region is outlined so you can compare it with its neighbours.",
    },
    "variability": {
        "farmer": "A big swing means some months are much riskier than others, so timing matters; a small swing means the pressure is steady all year.",
        "forester": "A big swing means the risky periods are distinct; a small swing means the pressure barely changes through the year.",
        "advisor": "The swing tells you how much timing-based advice can help: large swing, strong seasonal advice; small swing, year-round measures.",
        "producer": "A large swing means intake risk changes a lot through the year; a small swing means controls should be constant.",
        "distributor": "A large swing means handling care depends strongly on the season; a small swing means it does not.",
        "policy_maker": "The size of the swing shows how seasonal this hazard is in the region, which shapes whether measures should be seasonal or permanent.",
        "technician": "Standard deviation and range of the daily model output over the period; the yearly-peak range shows inter-annual variation of the seasonal maximum.",
        "default": "This is how much the value goes up and down. A big swing means some periods are much riskier than others.",
    },
    "uncertainty": {
        "farmer": "Treat the numbers as an indication of when risk is higher or lower, not as exact values you can plan to the decimal.",
        "forester": "Use the results for timing and comparison, not as exact measurements.",
        "advisor": "When you pass these results on, say clearly that the model gives no margin of error.",
        "producer": "Use the results to compare periods and regions, not as a guaranteed level for acceptance decisions.",
        "distributor": "Use the results to compare periods and origins; they are not exact measurements.",
        "policy_maker": "Decisions based on these outputs should allow for an unknown margin of error; ask for validated model runs before setting thresholds.",
        "technician": "No confidence intervals, ensemble spread or validation error are supplied by the source model; treat outputs as point estimates of unknown precision.",
        "default": "The model gives no margin of error, so use these numbers to compare and to see trends, not as exact values.",
    },
}

ROLE_LABELS = {"farmer": "farmer", "forester": "forester", "advisor": "advisor", "producer": "producer", "distributor": "distributor", "policy_maker": "policy maker", "technician": "technician"}


def role_hints_for(user):
    role = getattr(getattr(user, "profile", None), "role", "") or ""
    key = role if role in ROLE_LABELS else "default"
    return {chart: texts.get(key, texts["default"]) for chart, texts in ROLE_HINTS.items()}, ROLE_LABELS.get(key, "")


class _OwnedRunMixin(LoginRequiredMixin):
    def get_run(self):
        return get_object_or_404(
            AssessmentRun.active_objects.select_related("crop", "hazard", "situation", "parent_run")
            .defer("parent_run__snapshot"),
            pk=self.kwargs["run_id"],
            user=self.request.user,
        )


def _ensure_snapshot_schema(run):
    """
    Runs stored under an older snapshot schema are rebuilt once from the records
    the first time they are opened - schema 1 plotted the model curve's end
    value, schema 2 the AUC growth-potential index. Cached derived datasets
    (seasonal, geographic) are dropped so they recompute on the same basis.

    If the index has not been backfilled yet for this run's scope, the old
    snapshot is kept rather than freezing an empty chart.
    """
    snap = run.snapshot or {}
    if snap.get("schema") == SNAPSHOT_SCHEMA:
        return snap
    if not run.crop or not run.hazard:
        return snap
    plant, pathogen = concept_identifier(run.crop), concept_identifier(run.hazard)
    qs, _ = _resolve_pathogen_queryset(plant, pathogen, run.nuts2_code, start_date=run.start_date, end_date=run.end_date)
    rebuilt = build_snapshot(qs, run.resolution)
    if rebuilt["stats"]["days"] and rebuilt["stats"]["mean"] is None:
        return snap  # records exist but carry no index yet: backfill pending
    run.snapshot = rebuilt
    run.save(update_fields=["snapshot"])
    return rebuilt


class AssessmentOutcomeView(_OwnedRunMixin, TemplateView):
    template_name = "lumenix/assessment_outcome.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        run = self.get_run()
        log_event(self.request, UserEvent.Event.OUTCOME_VIEWED, run_id=run.id,
                  seconds_since_run=int((timezone.now() - run.created_at).total_seconds()))
        snap = _ensure_snapshot_schema(run)
        stats = snap.get("stats") or {}
        fetched_ms = stats.get("fetched_at_ms")
        retrieved_at = timezone.datetime.fromtimestamp(fetched_ms / 1000, tz=timezone.get_current_timezone()) if fetched_ms else None
        ctx.update({
            "run": run,
            "snapshot": snap,
            "stats": stats,
            # Keys present even when empty: the template passes provenance.model_title
            # as a filter argument, and Django raises on a missing filter argument
            # instead of rendering it blank. A "no data" run stores provenance as {},
            # so its outcome page was a 500.
            "provenance": {"model_id": "", "model_title": "", "variable_name": "", **(snap.get("provenance") or {})},
            "variability": snap.get("variability") or {},
            "retrieved_at": retrieved_at,
            "role_hints": role_hints_for(self.request.user)[0],
            "role_word": role_hints_for(self.request.user)[1],
            "role_article": "an" if role_hints_for(self.request.user)[1][:1] in "aeiou" else "a",
            "newer_runs": run.reruns.filter(status=1).defer("snapshot").order_by("-created_at")[:3],
            "show_technical": getattr(getattr(self.request.user, "profile", None), "show_technical_details", False),
            "outlook_unavailable": outlook.unavailable_reason(
                run.start_date.year, run.end_date.year, outlook.current_year()
            ),
        })
        return ctx


class AssessmentRunAgainView(_OwnedRunMixin, View):
    """New run with the same frozen inputs and freshly read data, linked to the original."""

    def post(self, request, *args, **kwargs):
        run = self.get_run()
        plant, pathogen = concept_identifier(run.crop) if run.crop else "", concept_identifier(run.hazard) if run.hazard else ""
        qs, resolved = _resolve_pathogen_queryset(plant, pathogen, run.nuts2_code, start_date=run.start_date, end_date=run.end_date)
        new = AssessmentRun.objects.create(
            user=request.user, situation=run.situation, parent_run=run,
            name=run.name, purpose=run.purpose, location_label=run.location_label,
            latitude=run.latitude, longitude=run.longitude, nuts2_code=resolved or run.nuts2_code, nuts2_name=run.nuts2_name,
            crop=run.crop, hazard=run.hazard, crop_label=run.crop_label, hazard_label=run.hazard_label,
            start_date=run.start_date, end_date=run.end_date, resolution=run.resolution,
            model_uuid=run.model_uuid, model_name=run.model_name,
            run_status=AssessmentRun.Status.COMPLETED if qs.exists() else AssessmentRun.Status.NO_DATA,
            snapshot=build_snapshot(qs, run.resolution),
        )
        log_event(request, UserEvent.Event.RUN_AGAIN, from_run_id=run.id, run_id=new.id)
        return redirect("assessment-outcome", run_id=new.id)


class AssessmentExportView(_OwnedRunMixin, View):
    """CSV export of the stored series with enough context to identify the run."""

    def get(self, request, *args, **kwargs):
        run = self.get_run()
        log_event(request, UserEvent.Event.EXPORTED, run_id=run.id)
        snap = run.snapshot or {}
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="ambrosia-{run.run_code}.csv"'
        w = csv.writer(response)
        for key, value in [
            ("run", run.run_code), ("name", run.name), ("created_at", run.created_at.isoformat()),
            ("crop", run.crop_label), ("hazard", run.hazard_label), ("region", f"{run.nuts2_name} ({run.nuts2_code})"),
            ("period", f"{run.start_date.isoformat()} to {run.end_date.isoformat()}"), ("time_scale", run.resolution),
            ("model", run.model_name), ("model_uuid", run.model_uuid), ("unit", snap.get("unit", "")),
            ("status", run.run_status),
        ]:
            w.writerow([f"# {key}", value])
        for line in snap.get("limitations", []):
            w.writerow(["# limitation", line])
        w.writerow(["date", "value", "temperature_c", "days_aggregated"])
        for r in snap.get("series", []):
            w.writerow([r.get("date"), r.get("value"), r.get("temperature_c"), r.get("days")])
        return response


def _cached_derived(run, key, compute):
    """
    Derived datasets are frozen with the run: computed once, then stored in its
    snapshot. The outcome page requests several of them in parallel, so the
    store step re-reads the row under a lock and merges: a plain read-modify-
    write let the last request overwrite the others' results, and the cache
    never filled.
    """
    snap = run.snapshot or {}
    derived = snap.get("derived") or {}
    if key in derived:
        return derived[key]
    value = compute()  # the slow part, outside the lock
    with transaction.atomic():
        fresh = AssessmentRun.objects.select_for_update().get(pk=run.pk)
        snap = fresh.snapshot or {}
        derived = snap.get("derived") or {}
        derived.setdefault(key, value)  # a parallel request may have stored it first
        snap["derived"] = derived
        fresh.snapshot = snap
        fresh.save(update_fields=["snapshot"])
    run.snapshot = snap
    return derived[key]


SHARED_MAP_SECONDS = 60 * 60
SHARED_MAP_WAIT_SECONDS = 30


def _shared_map(run, kind, compute):
    """
    A map of all regions is the same for every user with this crop, hazard and
    period, and heavy to calculate. The first request calculates it and the
    others wait for that result, so a workshop room clicking together costs one
    calculation instead of one per person.
    """
    plant = concept_identifier(run.crop) if run.crop else ""
    pathogen = concept_identifier(run.hazard) if run.hazard else ""
    synced = PathogenQuerySpec.objects.filter(
        plant__in=identifier_variants(plant), pathogen__in=identifier_variants(pathogen)
    ).aggregate(at=Max("last_synced_at"))["at"]
    # The last sync is part of the key, so newly loaded regions show up at once.
    key = f"map:{kind}:{run.crop_id}:{run.hazard_id}:{int(synced.timestamp()) if synced else 0}"
    lock = f"{key}:lock"
    give_up = time.monotonic() + SHARED_MAP_WAIT_SECONDS
    while (value := cache.get(key)) is None:
        mine = cache.add(lock, 1, SHARED_MAP_WAIT_SECONDS)
        if mine or time.monotonic() > give_up:
            try:
                value = compute()
                cache.set(key, value, SHARED_MAP_SECONDS)
                return value
            finally:
                if mine:
                    cache.delete(lock)
        time.sleep(0.2)
    return value


class AssessmentRegionalChangeView(_OwnedRunMixin, View):
    """
    Change in the growth-potential index per NUTS2 region between two year
    windows - the spec's delta map. Shares the comparison chart's window rules,
    so both cards always describe the same two climates.

    Like the outlook, only the default windows are frozen with the run: storing
    every pair a user tries would grow the snapshot without bound.
    """

    def get(self, request, *args, **kwargs):
        run = self.get_run()
        comparison = AssessmentGrowthComparisonView()
        comparison.kwargs, comparison.request = self.kwargs, request
        try:
            baseline, future = comparison._windows(request, run)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

        plant = concept_identifier(run.crop) if run.crop else ""
        pathogen = concept_identifier(run.hazard) if run.hazard else ""
        kind = f"regional_change:{baseline[0]}-{baseline[1]}:{future[0]}-{future[1]}"

        def compute():
            return _shared_map(run, kind, lambda: regional_change(plant, pathogen, baseline, future))

        is_default = (*baseline, *future) == comparison._default_windows(run.start_date.year, run.end_date.year)
        values = _cached_derived(run, kind, compute) if is_default else compute()
        return JsonResponse({
            "values": values,
            "selected": run.nuts2_code,
            "baseline": {"start": baseline[0], "end": baseline[1]},
            "future": {"start": future[0], "end": future[1]},
            "regions": len(values),
            "unit": "change in modelled growth potential (log10 CFU/g x h)",
            "crosses_seam": crosses_seam(baseline, future),
            "seam_year": TEMPERATURE_SEAM_YEAR,
        })


class AssessmentGrowthComparisonView(_OwnedRunMixin, View):
    """
    Mean growth-potential index per calendar month over two year windows - the
    WP4 baseline-versus-future comparison. Windows are user-chosen but must
    cover several years each: a single year shows weather, not climate (picking
    one year per side gives the wrong sign of change roughly 10% of the time).
    """

    MIN_WINDOW_YEARS = 5

    def get(self, request, *args, **kwargs):
        run = self.get_run()
        try:
            (b1, b2), (f1, f2) = self._windows(request, run)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

        plant = concept_identifier(run.crop) if run.crop else ""
        pathogen = concept_identifier(run.hazard) if run.hazard else ""
        qs, _ = _resolve_pathogen_queryset(
            plant, pathogen, run.nuts2_code, start_date=run.start_date, end_date=run.end_date
        )

        baseline, future = window_summary(qs, b1, b2), window_summary(qs, f1, f2)
        return JsonResponse({
            "baseline": baseline,
            "future": future,
            "deltas": month_deltas(baseline["months"], future["months"]),
            "crosses_seam": crosses_seam((b1, b2), (f1, f2)),
            "seam_year": TEMPERATURE_SEAM_YEAR,
        })

    def _default_windows(self, lo, hi):
        """
        Both windows on the same side of the temperature seam whenever the run
        allows: the 30-year normals 2006-2035 and 2066-2095 when the run covers
        them, else the run's years from 2006 split in half, else the whole span
        split in half (the response then flags the crossing). A short run
        cannot host two windows.
        """
        seam = TEMPERATURE_SEAM_YEAR
        if lo <= seam and hi >= 2095:
            return (seam, seam + 29, 2066, 2095)
        start = lo
        if lo < seam <= hi and hi - seam + 1 >= 2 * self.MIN_WINDOW_YEARS:
            start = seam
        span = hi - start + 1
        if span < 2 * self.MIN_WINDOW_YEARS:
            raise ValueError(
                f"This run covers only {span} year(s) ({lo}–{hi}); the comparison needs "
                f"at least {2 * self.MIN_WINDOW_YEARS} — two windows of {self.MIN_WINDOW_YEARS}."
            )
        mid = start + span // 2
        return (start, mid - 1, mid, hi)

    def _windows(self, request, run):
        defaults = self._default_windows(run.start_date.year, run.end_date.year)

        def year_param(name, default):
            raw = (request.GET.get(name) or "").strip()
            if not raw:
                return default
            if not raw.isdigit() or not 1900 <= int(raw) <= 2100:
                raise ValueError(f"{name} must be a year between 1900 and 2100.")
            return int(raw)

        b1 = year_param("base_start", defaults[0])
        b2 = year_param("base_end", defaults[1])
        f1 = year_param("future_start", defaults[2])
        f2 = year_param("future_end", defaults[3])
        for start, end, label in ((b1, b2, "baseline"), (f1, f2, "future")):
            if end < start:
                raise ValueError(f"The {label} window ends before it starts.")
            if end - start + 1 < self.MIN_WINDOW_YEARS:
                raise ValueError(
                    f"The {label} window must cover at least {self.MIN_WINDOW_YEARS} years - "
                    f"a single year shows weather, not climate."
                )
        return (b1, b2), (f1, f2)


class AssessmentOutlookView(_OwnedRunMixin, TemplateView):
    """
    Short, medium and long-term outlook for one run, on its own page so the
    outcome page does not grow another card. The numbers come from
    AssessmentOutlookDataView; this only frames them.
    """

    template_name = "lumenix/assessment_outlook.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        run = self.get_run()
        this_year = outlook.current_year()
        lo, hi = run.start_date.year, run.end_date.year
        log_event(self.request, UserEvent.Event.OUTLOOK_VIEWED, run_id=run.id)
        ctx.update({
            "run": run,
            "this_year": this_year,
            "unavailable": outlook.unavailable_reason(lo, hi, this_year),
            # Set when the run's period is over and is itself the reference.
            "own_period": outlook.own_period(lo, hi, this_year),
            "min_window_years": outlook.MIN_WINDOW_YEARS,
            "recent_past_years": outlook.RECENT_PAST_YEARS,
            "short_term_years": outlook.SHORT_TERM_YEARS,
            "mid_century": outlook.MID_CENTURY,
            "end_of_data": outlook.END_OF_DATA,
        })
        return ctx


class AssessmentOutlookDataView(_OwnedRunMixin, View):
    """
    The outlook's windows and numbers. Windows default from the run's years
    with data (see services.outlook.default_windows) and can be changed with
    <key>_start / <key>_end parameters, validated server-side. A run whose
    period is over is the reference itself, and its horizons are read from the
    years after it (see services.outlook.own_period).

    The default view is frozen with the run like the other derived datasets;
    changed windows are computed on request, since caching every combination a
    user tries would grow the snapshot without bound.
    """

    def get(self, request, *args, **kwargs):
        run = self.get_run()
        plant = concept_identifier(run.crop) if run.crop else ""
        pathogen = concept_identifier(run.hazard) if run.hazard else ""
        qs, _ = _resolve_pathogen_queryset(
            plant, pathogen, run.nuts2_code, start_date=run.start_date, end_date=run.end_date
        )
        # The run's own years, narrowed to the data: a run ending in 2100 has
        # nothing after 2095, and its windows should not reach into the gap.
        span = qs.aggregate(first=Min("observed_on"), last=Max("observed_on"))
        if not span["first"]:
            return JsonResponse({"error": "No data is available for this run."}, status=404)
        run_lo, run_hi = span["first"].year, span["last"].year
        this_year = outlook.current_year()
        lo, hi = run_lo, run_hi

        reference = outlook.own_period(run_lo, run_hi, this_year)
        if reference:
            # Same region, crop and hazard, from the run's start to the end of the data.
            qs, _ = _resolve_pathogen_queryset(plant, pathogen, run.nuts2_code, start_date=run.start_date)
            hi = qs.aggregate(last=Max("observed_on"))["last"].year
        labels = outlook.labels_for(reference)

        try:
            overrides = outlook.parse_overrides(request.GET)
            windows = outlook.resolve_windows(lo, hi, this_year, overrides, reference)
        except outlook.OutlookError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        if not any(windows[key] for key in outlook.HORIZONS):
            reason = outlook.unavailable_reason(run_lo, run_hi, this_year) or (
                f"The data for this region ends in {hi}, too soon after {this_year} for an outlook."
            )
            return JsonResponse({"error": reason}, status=400)

        if overrides:
            log_event(request, UserEvent.Event.OUTLOOK_EDITED, run_id=run.id,
                      windows={key: list(years) for key, years in overrides.items()})
            data = outlook.build_outlook(qs, windows, labels)
        else:
            signature = ",".join(f"{key}{w[0]}-{w[1]}" for key, w in windows.items() if w)
            data = _cached_derived(run, f"outlook:{signature}", lambda: outlook.build_outlook(qs, windows, labels))

        defaults = outlook.default_windows(lo, hi, this_year, reference)
        return JsonResponse({
            "this_year": this_year,
            "crosses_seam": crosses_seam(*[w for w in windows.values() if w]),
            "seam_year": TEMPERATURE_SEAM_YEAR,
            "range": {"start": lo, "end": hi},
            "own_period": list(reference) if reference else None,
            "defaults": {key: (list(w) if w else None) for key, w in defaults.items()},
            "edited": sorted(overrides),
            "windows": data,
            "min_window_years": outlook.MIN_WINDOW_YEARS,
            "unit": "log₁₀ CFU/g × h",
        })


class AssessmentSeasonalView(_OwnedRunMixin, View):
    def get(self, request, *args, **kwargs):
        run = self.get_run()

        def compute():
            plant, pathogen = concept_identifier(run.crop) if run.crop else "", concept_identifier(run.hazard) if run.hazard else ""
            qs, _ = _resolve_pathogen_queryset(plant, pathogen, run.nuts2_code, start_date=run.start_date, end_date=run.end_date)
            return {"rows": seasonal_matrix(qs), "unit": "growth-potential index (AUC)"}

        return JsonResponse(_cached_derived(run, "seasonal", compute))


class AssessmentGeographicView(_OwnedRunMixin, View):
    def get(self, request, *args, **kwargs):
        run = self.get_run()

        def compute():
            plant, pathogen = concept_identifier(run.crop) if run.crop else "", concept_identifier(run.hazard) if run.hazard else ""
            values = _shared_map(
                run, f"geographic:{run.start_date}:{run.end_date}",
                lambda: geographic_means(plant, pathogen, run.start_date, run.end_date),
            )
            return {"values": values, "selected": run.nuts2_code, "unit": "growth-potential index (AUC)", "regions": len(values)}

        return JsonResponse(_cached_derived(run, "geographic", compute))
