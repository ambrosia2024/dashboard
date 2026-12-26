# lumenix/views/ambra.py
"""
Ask Ambra for an assessment run: a persisted, per-user conversation.

The question is saved, the chart context is built server-side from the run's
stored snapshot (the browser never supplies datapoints), the answer streams
through the existing chart_qa_stream view, and the completed answer is saved.
"""

import json

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.views import View

from lumenix.models import AmbraMessage, AssessmentRun
from lumenix.views.chart_ai import FAILURE_MESSAGES, chart_qa_stream

CHART_FOR_AMBRA = "c2_pathogen_over_time"
MAX_QUESTION = 1000


def _run_context(run):
    snap = run.snapshot or {}
    # The whole series: chart_ai computes its stats from every point and then
    # sends the model an even sample.
    series = snap.get("series") or []
    stats = snap.get("stats") or {}
    scale = run.get_resolution_display().lower()
    # The role-adapted framing in chart_ai reads these two keys; the view mode
    # follows the user's self-declared role (see PreferencesView).
    profile = getattr(run.user, "profile", None)
    mode = getattr(profile, "dashboard_mode", None) if profile else None
    return {
        "dashboard_view_code": mode.code if mode else "",
        "dashboard_view_label": mode.label if mode else "",
        "assessment": run.run_code,
        "name": run.name,
        "crop": run.crop_label,
        "hazard": run.hazard_label,
        "region": f"{run.nuts2_name} ({run.nuts2_code})",
        "period": f"{run.start_date.isoformat()} to {run.end_date.isoformat()}",
        "time_scale": run.resolution,
        "model": run.model_name,
        "unit": snap.get("unit", "model output"),
        "uncertainty": "not supplied by the model; do not present variability as uncertainty",
        "variability_of_output": snap.get("variability") or "not computed",
        "note": "demonstrator output from a packaged/fresh-cut product model; not a validated risk prediction",
        "chart_kind": "line: modelled growth potential over time",
        # Each point is a period mean, so the highest point is not the highest
        # day. Both are supplied, plainly labelled, so an answer about "the
        # highest value" cannot contradict the figures shown beside the chart.
        "chart_points_are": f"{scale} means of the daily growth-potential index (AUC)",
        "highest_point_caveat": (
            f"the largest chart point is the highest {scale} mean, not the highest single day"
        ),
        "mean_of_daily_values": stats.get("mean"),
        "highest_single_day": stats.get("max"),
        "highest_single_day_on": stats.get("peak_date"),
        "lowest_single_day": stats.get("min"),
        "days_of_data": stats.get("days"),
        "chart_points": [{"date": r.get("date"), "value": r.get("value"), "temperature_c": r.get("temperature_c")} for r in series],
    }


class _OwnedRun(LoginRequiredMixin, View):
    def get_run(self):
        return get_object_or_404(AssessmentRun.active_objects, pk=self.kwargs["run_id"], user=self.request.user)


class AmbraMessagesView(_OwnedRun):
    """GET the conversation; POST {"action": "clear"} deletes it."""

    def get(self, request, *args, **kwargs):
        run = self.get_run()
        msgs = AmbraMessage.objects.filter(run=run, user=request.user)
        return JsonResponse({"messages": [{"id": m.id, "role": m.role, "content": m.content, "at": m.created_at.isoformat()} for m in msgs]})

    def post(self, request, *args, **kwargs):
        run = self.get_run()
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = {}
        if payload.get("action") == "clear":
            deleted, _ = AmbraMessage.objects.filter(run=run, user=request.user).delete()
            return JsonResponse({"cleared": deleted})
        return JsonResponse({"error": "Unknown action."}, status=400)


class AmbraAskView(_OwnedRun):
    """POST {"question": ...} → text/plain token stream; both turns are persisted."""

    def post(self, request, *args, **kwargs):
        run = self.get_run()
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"error": "Invalid JSON payload."}, status=400)
        question = (payload.get("question") or "").strip()[:MAX_QUESTION]
        if not question:
            return JsonResponse({"error": "Question is required."}, status=400)

        # Hand the existing view a body built from the stored snapshot, not from the client.
        request._body = json.dumps({"question": question, "context": _run_context(run)}).encode("utf-8")
        upstream = chart_qa_stream(request, CHART_FOR_AMBRA)
        if not isinstance(upstream, StreamingHttpResponse):
            return upstream  # over the limit, or a configuration/validation error: nothing to keep

        AmbraMessage.objects.create(run=run, user=request.user, role=AmbraMessage.Role.USER, content=question)

        def capture():
            parts = []
            try:
                for chunk in upstream.streaming_content:
                    text = chunk.decode("utf-8", "ignore") if isinstance(chunk, bytes) else str(chunk)
                    parts.append(text)
                    yield text
            finally:
                answer = "".join(parts).strip()
                # An outage notice is shown, not remembered as an answer.
                if answer and answer not in FAILURE_MESSAGES:
                    AmbraMessage.objects.create(run=run, user=request.user, role=AmbraMessage.Role.AMBRA, content=answer)

        return StreamingHttpResponse(capture(), content_type="text/plain; charset=utf-8")


class AmbraDownloadView(_OwnedRun):
    def get(self, request, *args, **kwargs):
        run = self.get_run()
        lines = [
            f"Ask Ambra — {run.run_code} {run.name}",
            f"{run.crop_label} · {run.hazard_label} · {run.nuts2_name} ({run.nuts2_code}) · {run.start_date} to {run.end_date}",
            "Ambra answers only from this assessment's data. Ambra can make mistakes; verify before relying on it.",
            "",
        ]
        for m in AmbraMessage.objects.filter(run=run, user=request.user):
            who = "You" if m.role == AmbraMessage.Role.USER else "Ambra"
            lines.append(f"[{m.created_at:%Y-%m-%d %H:%M}] {who}:\n{m.content}\n")
        response = HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="ambra-{run.run_code}.txt"'
        return response
