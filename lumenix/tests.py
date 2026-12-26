from django.test import SimpleTestCase, override_settings

from lumenix.views.chart_ai import (
    _delta_reasoning,
    _scaleway_chat_url,
    _scaleway_request_payload,
)


class ScalewayChatConfigurationTests(SimpleTestCase):
    @override_settings(
        SCW_AI_BASE_URL="https://api.scaleway.ai/project-id/v1/",
        SCW_AI_MODEL="qwen3.5-397b-a17b",
        SCW_AI_MAX_TOKENS=16384,
        SCW_AI_TEMPERATURE=0.6,
        SCW_AI_TOP_P=0.95,
        SCW_AI_PRESENCE_PENALTY=0,
    )
    def test_scaleway_request_configuration(self):
        self.assertEqual(
            _scaleway_chat_url(),
            "https://api.scaleway.ai/project-id/v1/chat/completions",
        )

        payload = _scaleway_request_payload("system prompt", "user prompt")

        self.assertEqual(payload["model"], "qwen3.5-397b-a17b")
        self.assertEqual(payload["max_tokens"], 16384)
        self.assertEqual(payload["temperature"], 0.6)
        self.assertEqual(payload["top_p"], 0.95)
        self.assertEqual(payload["presence_penalty"], 0)
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["response_format"], {"type": "text"})
        self.assertEqual(
            payload["messages"],
            [
                {"role": "system", "content": "system prompt"},
                {"role": "user", "content": "user prompt"},
            ],
        )


class ScalewayReasoningTests(SimpleTestCase):
    """qwen3.5-397b-a17b reasons by default, which is what made answers feel slow."""

    @override_settings(SCW_AI_REASONING_EFFORT="none")
    def test_reasoning_disabled_by_default(self):
        payload = _scaleway_request_payload("system prompt", "user prompt")
        self.assertEqual(payload["reasoning_effort"], "none")

    @override_settings(SCW_AI_REASONING_EFFORT="medium")
    def test_reasoning_effort_is_configurable(self):
        payload = _scaleway_request_payload("system prompt", "user prompt")
        self.assertEqual(payload["reasoning_effort"], "medium")

    @override_settings(SCW_AI_REASONING_EFFORT="")
    def test_blank_effort_omits_the_field(self):
        """An empty value must leave the upstream default untouched."""
        payload = _scaleway_request_payload("system prompt", "user prompt")
        self.assertNotIn("reasoning_effort", payload)

    def test_delta_reasoning_accepts_both_spellings(self):
        self.assertEqual(_delta_reasoning({"reasoning": "a"}), "a")
        self.assertEqual(_delta_reasoning({"reasoning_content": "b"}), "b")
        self.assertIsNone(_delta_reasoning({"content": "c"}))


class GrowthPotentialMathTests(SimpleTestCase):
    """The WP4 FSKX index: left Riemann sum of max(0, y - y0) up to t_eval."""

    def test_curve_auc_matches_hand_computation(self):
        from lumenix.services.growth_potential import curve_auc

        curve = [[0.0, 4.0], [10.0, 4.5], [20.0, 5.0], [30.0, 5.0]]
        # left sum: 0.0*10 + 0.5*10 + 1.0*10
        self.assertAlmostEqual(curve_auc(curve, 30.0), 15.0)

    def test_curve_auc_truncates_at_t_eval(self):
        from lumenix.services.growth_potential import curve_auc

        curve = [[0.0, 4.0], [10.0, 4.5], [20.0, 5.0], [30.0, 5.0]]
        # 0.0*10 + 0.5*5: the second step is clipped at t_eval=15
        self.assertAlmostEqual(curve_auc(curve, 15.0), 2.5)

    def test_decay_below_y0_contributes_nothing(self):
        from lumenix.services.growth_potential import curve_auc

        curve = [[0.0, 4.0], [10.0, 3.0], [20.0, 2.0]]
        self.assertAlmostEqual(curve_auc(curve, 20.0), 0.0)

    def test_degenerate_curves_return_none(self):
        from lumenix.services.growth_potential import curve_auc

        self.assertIsNone(curve_auc([], 48.0))
        self.assertIsNone(curve_auc([[0.0, 4.0]], 48.0))

    def test_interpolation_is_linear_and_bounded(self):
        from lumenix.services.growth_potential import interpolate

        samples = [[0.0, 0.0], [10.0, 100.0]]
        self.assertAlmostEqual(interpolate(samples, 2.5), 25.0)
        self.assertAlmostEqual(interpolate(samples, 0.0), 0.0)
        self.assertIsNone(interpolate(samples, -0.1), "no extrapolation below the sampled range")
        self.assertIsNone(interpolate(samples, 10.1), "no extrapolation above the sampled range")
        self.assertIsNone(interpolate(samples, float("nan")))
        self.assertIsNone(interpolate(samples, None))


from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


# The default file cache outlives a test run, so tests that count or cache use this one.
LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "audit-tests"}}


@override_settings(CACHES=LOCMEM_CACHE)
class GrowthComparisonEndpointTests(TestCase):
    """The baseline-versus-future endpoint, on synthetic records with known AUC."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import AssessmentRun, PathogenConcentrationRecord

        from lumenix.models import UserProfile

        # A complete profile, or EnforceProfileCompletionMiddleware redirects
        # every page to the profile/preferences flow instead of answering.
        cls.user = get_user_model().objects.create_user(
            "tester", password="x", first_name="Test", last_name="User"
        )
        UserProfile.objects.update_or_create(user=cls.user, defaults={"role": "farmer"})

        from lumenix.models import Concept, Vocabulary

        vocab = Vocabulary.objects.create(id="plants")
        crop = Concept.objects.create(
            vocabulary=vocab, uri="https://example.org/vocab#concept/plant/lettuce"
        )
        hazard = Concept.objects.create(
            vocabulary=vocab, uri="https://example.org/vocab#concept/pathogen/salmonella"
        )
        rows = []
        # June 1st of every year 2006-2025 (after the temperature seam): index 10
        # in the first decade, 30 in the second, so the window means are unambiguous.
        for year in range(2006, 2026):
            for code in ("ZZ99", "ZZ88"):
                rows.append(PathogenConcentrationRecord(
                    plant="lettuce", pathogen="salmonella", nuts_code=code,
                    observed_on=date(year, 6, 1), pathogen_model_value=5.0,
                    growth_potential_auc=(10.0 if year < 2016 else 30.0) + (0.0 if code == "ZZ99" else 5.0),
                    temperature_c=(12.0 if year < 2016 else 15.0), status=1,
                ))
        PathogenConcentrationRecord.objects.bulk_create(rows)
        cls.assessment = AssessmentRun.objects.create(
            user=cls.user, name="t", nuts2_code="ZZ99", nuts2_name="Testland",
            crop=crop, hazard=hazard,
            start_date=date(2006, 1, 1), end_date=date(2025, 12, 31),
            resolution="yearly", run_status="completed", snapshot={},
        )

    def test_split_defaults_and_window_means(self):
        self.client.force_login(self.user)
        data = self.client.get(reverse("assessment-growth-comparison", args=[self.assessment.id])).json()
        self.assertEqual((data["baseline"]["start"], data["baseline"]["end"]), (2006, 2015))
        self.assertEqual((data["future"]["start"], data["future"]["end"]), (2016, 2025))
        self.assertFalse(data["crosses_seam"])
        june_base = next(m for m in data["baseline"]["months"] if m["month"] == 6)
        june_fut = next(m for m in data["future"]["months"] if m["month"] == 6)
        self.assertEqual(june_base["value"], 10.0)
        self.assertEqual(june_fut["value"], 30.0)
        self.assertIsNone(next(m for m in data["baseline"]["months"] if m["month"] == 1)["value"])

    def test_month_carries_temperature_and_deltas(self):
        """The feedback asked for the temperature change beside the index change."""
        self.client.force_login(self.user)
        data = self.client.get(reverse("assessment-growth-comparison", args=[self.assessment.id])).json()
        june_base = next(m for m in data["baseline"]["months"] if m["month"] == 6)
        june_fut = next(m for m in data["future"]["months"] if m["month"] == 6)
        june_delta = next(d for d in data["deltas"] if d["month"] == 6)
        self.assertEqual(june_base["temperature_c"], 12.0)
        self.assertEqual(june_fut["temperature_c"], 15.0)
        self.assertEqual(june_delta["delta_temperature_c"], 3.0)
        self.assertEqual(june_delta["delta"], 20.0)
        self.assertEqual(june_delta["delta_pct"], 200.0)
        self.assertEqual(data["baseline"]["mean_temperature_c"], 12.0)

    def test_regional_change_map(self):
        self.client.force_login(self.user)
        data = self.client.get(reverse("assessment-regional-change", args=[self.assessment.id])).json()
        self.assertEqual(data["regions"], 2)
        self.assertEqual(data["selected"], "ZZ99")
        self.assertEqual(data["values"]["ZZ99"]["baseline"], 10.0)
        self.assertEqual(data["values"]["ZZ99"]["future"], 30.0)
        self.assertEqual(data["values"]["ZZ99"]["delta"], 20.0)
        self.assertEqual(data["values"]["ZZ88"]["delta"], 20.0)
        self.assertEqual(data["values"]["ZZ99"]["delta_temperature_c"], 3.0)

    def _regional_change(self, run, **params):
        self.client.force_login(run.user)
        return self.client.get(reverse("assessment-regional-change", args=[run.id]), params).json()

    def test_same_map_is_calculated_once_for_everybody(self):
        from lumenix.models import AssessmentRun, PathogenQuerySpec, UserProfile
        from lumenix.services.assessment import regional_change

        neighbour = get_user_model().objects.create_user("neighbour", password="x", first_name="N", last_name="B")
        UserProfile.objects.update_or_create(user=neighbour, defaults={"role": "farmer"})
        mine, theirs = self.assessment, AssessmentRun.objects.get(pk=self.assessment.pk)
        theirs.pk, theirs.user = None, neighbour
        theirs.save()
        self.client.force_login(neighbour)

        with _patch("lumenix.views.assessment.regional_change", side_effect=regional_change) as heavy:
            first, second = self._regional_change(mine), self._regional_change(theirs)
            self.assertEqual(first["values"], second["values"])
            self.assertEqual(heavy.call_count, 1)

            # Newly loaded data must not wait for the shared copy to expire.
            PathogenQuerySpec.objects.create(
                name="s", plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
                start_date=date(2006, 1, 1), end_date=date(2025, 12, 31), last_synced_at=timezone.now(),
            )
            theirs.snapshot = {}
            theirs.save()
            self._regional_change(theirs)
            self.assertEqual(heavy.call_count, 2)

    def test_only_the_default_windows_are_stored_in_the_run(self):
        self._regional_change(self.assessment)
        custom = self._regional_change(self.assessment, base_start="2006", base_end="2012", future_start="2013", future_end="2025")
        self.assertEqual(custom["baseline"], {"start": 2006, "end": 2012})
        self.assessment.refresh_from_db()
        self.assertEqual(list(self.assessment.snapshot["derived"]), ["regional_change:2006-2015:2016-2025"])

    def test_relative_change_floor_suppresses_tiny_baselines(self):
        """A near-zero baseline must not report a vast percentage change."""
        from lumenix.models import PathogenConcentrationRecord

        PathogenConcentrationRecord.objects.filter(
            nuts_code="ZZ99", observed_on__year__lt=2016
        ).update(growth_potential_auc=0.01)
        self.client.force_login(self.user)
        data = self.client.get(reverse("assessment-growth-comparison", args=[self.assessment.id])).json()
        june_delta = next(d for d in data["deltas"] if d["month"] == 6)
        self.assertIsNotNone(june_delta["delta"], "the absolute change is still reported")
        self.assertIsNone(june_delta["delta_pct"], "the relative change is suppressed below the floor")

    def test_short_window_is_refused(self):
        self.client.force_login(self.user)
        resp = self.client.get(
            reverse("assessment-growth-comparison", args=[self.assessment.id]),
            {"base_start": "2006", "base_end": "2008"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("at least 5 years", resp.json()["error"])

    def test_windows_across_the_seam_are_flagged_on_both_cards(self):
        """A baseline before 2006 against a future after it compares two datasets; both cards say so."""
        self.client.force_login(self.user)
        params = {"base_start": "1996", "base_end": "2005", "future_start": "2016", "future_end": "2025"}
        chart = self.client.get(reverse("assessment-growth-comparison", args=[self.assessment.id]), params).json()
        delta_map = self.client.get(reverse("assessment-regional-change", args=[self.assessment.id]), params).json()
        self.assertTrue(chart["crosses_seam"])
        self.assertTrue(delta_map["crosses_seam"])
        self.assertEqual(chart["seam_year"], 2006)

    def test_snapshot_upgrade_waits_for_backfill(self):
        from lumenix.models import PathogenConcentrationRecord
        from lumenix.views.assessment import _ensure_snapshot_schema

        PathogenConcentrationRecord.objects.filter(nuts_code="ZZ99").update(growth_potential_auc=None)
        self.assessment.snapshot = {"schema": 1, "series": [{"date": "2000-01-01", "value": 5.0}]}
        self.assessment.save(update_fields=["snapshot"])
        snap = _ensure_snapshot_schema(self.assessment)
        self.assertEqual(snap.get("schema"), 1, "old snapshot must survive until the index is backfilled")


from datetime import timedelta

from lumenix.services.cardinal_growth import INDICES, band_edges, index_payload, mu, response_curve


class CardinalModelMathTests(SimpleTestCase):
    """The Rosso (1993) CTMI as used for the Europe growth map."""

    def setUp(self):
        self.ecoli = INDICES["ecoli"]

    def test_cardinal_points(self):
        self.assertAlmostEqual(mu(self.ecoli.t_opt, self.ecoli), 1.0)
        self.assertEqual(mu(self.ecoli.t_min, self.ecoli), 0.0)
        self.assertEqual(mu(self.ecoli.t_max, self.ecoli), 0.0)
        self.assertEqual(mu(-5.0, self.ecoli), 0.0, "too cold: no growth")
        self.assertEqual(mu(50.0, self.ecoli), 0.0, "too hot: no growth")
        self.assertIsNone(mu(None, self.ecoli))
        self.assertIsNone(mu(float("nan"), self.ecoli))

    def test_rises_to_the_optimum_and_falls_after(self):
        rising = [mu(t, self.ecoli) for t in range(7, 37)]
        self.assertEqual(rising, sorted(rising))
        self.assertGreater(mu(40.0, self.ecoli), mu(44.0, self.ecoli))
        self.assertTrue(all(0.0 <= mu(t / 10, self.ecoli) <= 1.0 for t in range(-100, 500)))

    def test_registered_parameters_are_valid_for_the_ctmi(self):
        # The model is only defined for Topt above the midpoint of Tmin and Tmax.
        for index in INDICES.values():
            self.assertLess(index.t_min, index.t_opt)
            self.assertLess(index.t_opt, index.t_max)
            self.assertGreater(index.t_opt, (index.t_min + index.t_max) / 2, index.key)

    def test_response_curve_samples_the_plot_range(self):
        curve = response_curve(self.ecoli)
        self.assertEqual(curve[0], [-10.0, 0.0])
        self.assertEqual(curve[-1], [50.0, 0.0])
        self.assertIn([36.0, 1.0], curve)

    def test_band_edges_solve_the_threshold_crossings(self):
        edges = band_edges(self.ecoli)
        self.assertEqual([edge["threshold"] for edge in edges], [0.1, 0.4, 0.7])
        for edge in edges:
            self.assertAlmostEqual(mu(edge["rising"], self.ecoli), edge["threshold"], places=2)
            self.assertAlmostEqual(mu(edge["falling"], self.ecoli), edge["threshold"], places=2)
            self.assertLess(edge["rising"], self.ecoli.t_opt)
            self.assertGreater(edge["falling"], self.ecoli.t_opt)
        rising = [edge["rising"] for edge in edges]
        falling = [edge["falling"] for edge in edges]
        self.assertEqual(rising, sorted(rising), "bands follow one another up to the optimum")
        self.assertEqual(falling, sorted(falling, reverse=True), "and mirror on the way back down")

    def test_band_edges_are_sharper_than_the_sampled_curve(self):
        # The drawn zone edges need the real crossing: the half-degree sample
        # first reaches 0.1 at 13.5 C, which the legend used to round up to 14.
        edge = band_edges(self.ecoli)[0]["rising"]
        sampled = next(t for t, value in response_curve(self.ecoli) if value >= 0.1)
        self.assertLess(edge, sampled)
        self.assertEqual(round(edge), 13)

    def test_index_payload_carries_the_bands_for_the_curve_panel(self):
        payload = index_payload(self.ecoli)
        self.assertEqual(payload["bands"], band_edges(self.ecoli))
        self.assertEqual(payload["t_max"], self.ecoli.t_max)


class CardinalGrowthDataTests(TestCase):
    """Frames and the monthly table, on synthetic temperatures with known growth rates."""

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import PathogenConcentrationRecord, UserProfile

        cls.user = get_user_model().objects.create_user("mapper", password="x", first_name="Map", last_name="User")
        UserProfile.objects.update_or_create(user=cls.user, defaults={"role": "farmer"})
        cls.ecoli = INDICES["ecoli"]

        def record(code, day, temperature, pathogen="salmonella"):
            return PathogenConcentrationRecord(
                plant="lettuce", pathogen=pathogen, nuts_code=code, observed_on=day,
                temperature_c=temperature, status=1,
            )

        rows = []
        day = date(2001, 1, 1)
        while day <= date(2003, 12, 31):
            # ZZ01 is warm and one degree warmer each year; ZZ02 is below Tmin.
            rows.append(record("ZZ01", day, 20.0 + (day.year - 2001)))
            rows.append(record("ZZ02", day, 4.0))
            day += timedelta(days=1)
        for d in range(10):
            # A second crop + hazard pair on the same region-days: must count once.
            rows.append(record("ZZ01", date(2001, 1, 1) + timedelta(days=d), 20.0, pathogen="listeria"))
            # ZZ03 has only ten days: too few for a month or a year.
            rows.append(record("ZZ03", date(2001, 1, 1) + timedelta(days=d), 25.0))
        PathogenConcentrationRecord.objects.bulk_create(rows)
        # A day without a climate input.
        PathogenConcentrationRecord.objects.filter(
            nuts_code="ZZ01", observed_on=date(2001, 2, 1)
        ).update(temperature_c=float("nan"))

    def value(self, data, label, code, key="mu"):
        return data[key][data["frames"].index(label)][data["regions"].index(code)]

    def test_day_frames_match_the_python_formula(self):
        from lumenix.services.cardinal_growth import frames

        data = frames(self.ecoli, "day", 2001, 2001)
        self.assertEqual(len(data["frames"]), 365)
        self.assertEqual(data["regions"], ["ZZ01", "ZZ02", "ZZ03"])
        self.assertAlmostEqual(self.value(data, "2001-01-05", "ZZ01"), mu(20.0, self.ecoli), delta=0.001)
        self.assertAlmostEqual(self.value(data, "2001-01-05", "ZZ03"), mu(25.0, self.ecoli), delta=0.001)
        self.assertEqual(self.value(data, "2001-01-05", "ZZ02"), 0.0)
        self.assertIsNone(self.value(data, "2001-02-01", "ZZ01"), "a NaN day has no value")
        self.assertEqual(self.value(data, "2001-01-05", "ZZ01", "temperature"), 20.0)

    def test_monthly_build_counts_each_day_once(self):
        from lumenix.models import CardinalGrowthMonthly
        from lumenix.services.cardinal_growth import build_monthly

        build_monthly(self.ecoli)
        jan = CardinalGrowthMonthly.objects.get(index_key="ecoli", nuts_code="ZZ01", month=date(2001, 1, 1))
        self.assertEqual(jan.days, 31, "the second crop + hazard pair must not add days")
        self.assertAlmostEqual(jan.mu_mean, mu(20.0, self.ecoli), places=6)
        feb = CardinalGrowthMonthly.objects.get(index_key="ecoli", nuts_code="ZZ01", month=date(2001, 2, 1))
        self.assertEqual(feb.days, 27, "the NaN day is skipped")

        rows = CardinalGrowthMonthly.objects.count()
        build_monthly(self.ecoli)
        self.assertEqual(CardinalGrowthMonthly.objects.count(), rows, "a rebuild replaces, never duplicates")

        from lumenix.models import PathogenConcentrationRecord
        PathogenConcentrationRecord.objects.filter(nuts_code="ZZ03").delete()
        build_monthly(self.ecoli)
        self.assertFalse(CardinalGrowthMonthly.objects.filter(nuts_code="ZZ03").exists())

    def test_month_step_leaves_thin_months_empty(self):
        from lumenix.services.cardinal_growth import build_monthly, frames

        build_monthly(self.ecoli)
        data = frames(self.ecoli, "month", 2001, 2001)
        self.assertEqual(data["frames"][0], "2001-01")
        self.assertEqual(len(data["frames"]), 12)
        self.assertNotIn("ZZ03", data["regions"], "ten days do not make a month")
        self.assertAlmostEqual(self.value(data, "2001-01", "ZZ01"), mu(20.0, self.ecoli), delta=0.001)

    def test_year_step_and_rolling_window(self):
        from lumenix.services.cardinal_growth import build_monthly, frames

        build_monthly(self.ecoli)
        yearly = frames(self.ecoli, "year", 2001, 2003)
        self.assertEqual(yearly["frames"], ["2001", "2002", "2003"])
        self.assertNotIn("ZZ03", yearly["regions"], "ten days do not make a year")
        for year, temperature in ((2001, 20.0), (2002, 21.0), (2003, 22.0)):
            self.assertAlmostEqual(self.value(yearly, str(year), "ZZ01"), mu(temperature, self.ecoli), delta=0.001)

        windowed = frames(self.ecoli, "year", 2001, 2003, window=3)
        self.assertEqual(windowed["frames"], ["2001–2003"])
        expected = (mu(20.0, self.ecoli) * 364 + mu(21.0, self.ecoli) * 365 + mu(22.0, self.ecoli) * 365) / 1094
        self.assertAlmostEqual(self.value(windowed, "2001–2003", "ZZ01"), expected, delta=0.001)

    def test_gaps_name_the_missing_periods(self):
        from lumenix.models import PathogenConcentrationRecord
        from lumenix.services.cardinal_growth import build_monthly, frames

        PathogenConcentrationRecord.objects.filter(observed_on__range=(date(2002, 7, 1), date(2002, 12, 31))).delete()
        build_monthly(self.ecoli)
        self.assertEqual(frames(self.ecoli, "day", 2002, 2002)["gaps"], [{"from": "2002-07-01", "to": "2002-12-31", "frames": 184}])
        self.assertEqual(frames(self.ecoli, "week", 2002, 2002)["gaps"], [{"from": "2002-07-01", "to": "2002-12-23", "frames": 26}])
        self.assertEqual(frames(self.ecoli, "month", 2002, 2002)["gaps"], [{"from": "2002-07", "to": "2002-12", "frames": 6}])
        yearly = frames(self.ecoli, "year", 2001, 2003)
        self.assertEqual(yearly["frames"], ["2001", "2003"])
        self.assertEqual(yearly["gaps"], [{"from": "2002", "to": "2002", "frames": 1}])
        self.assertEqual(yearly["short_years"], [2002])
        self.assertEqual(frames(self.ecoli, "day", 2001, 2001)["gaps"], [], "one region's NaN day is not a gap")

    def test_endpoint_validates_the_period(self):
        url = reverse("pathogen-growth-frames")
        self.assertEqual(self.client.get(url, {"step": "day", "start": "2001", "end": "2001"}).status_code, 302)
        self.client.force_login(self.user)

        resp = self.client.get(url, {"step": "day", "start": "2001", "end": "2002"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("at most 1 year", resp.json()["error"])
        resp = self.client.get(url, {"step": "year", "start": "2001", "end": "2003", "window": "5"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("at least 5 years", resp.json()["error"])
        self.assertEqual(self.client.get(url, {"index": "nope", "start": "2001", "end": "2001"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"step": "hour", "start": "2001", "end": "2001"}).status_code, 400)

        data = self.client.get(url, {"step": "week", "start": "2001", "end": "2001"}).json()
        self.assertEqual(data["index"]["key"], "ecoli")
        self.assertEqual(len(data["mu"]), len(data["frames"]))
        self.assertEqual(len(data["mu"][0]), len(data["regions"]))

    def test_month_step_before_a_build_says_so(self):
        self.client.force_login(self.user)
        data = self.client.get(reverse("pathogen-growth-frames"), {"step": "month", "start": "2001", "end": "2001"}).json()
        self.assertEqual(data["frames"], [])
        self.assertIn("build_cardinal_growth", data["message"])

    def test_page_renders_with_its_config(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("pathogen-growth"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="gm-config"')
        self.assertContains(resp, "What this map is made of")
        self.assertNotContains(resp, "SCiO", msg_prefix="no partner names on the page")
        self.assertEqual(resp.context["default_year"], 2001, "2000 is not in the data, so the first year is used")


class PathogenApiAuthTests(TestCase):
    """
    Both endpoints were reachable without a session until December 2026, and
    CSRF did not stand in for authentication: a scripted caller reads a token
    off the public login page and sends it back. These tests pin the gate.
    """

    def test_meta_refuses_an_anonymous_caller(self):
        response = self.client.get(
            reverse("risk-chart-pathogen-meta"),
            {"plant": "lettuce", "pathogen": "salmonella", "nutsCode": "ZZ99"},
        )
        self.assertEqual(response.status_code, 403)

    def test_query_refuses_an_anonymous_caller(self):
        response = self.client.post(
            reverse("risk-chart-pathogen-query"),
            data={"plant": "lettuce", "pathogen": "salmonella", "nutsCode": "ZZ99",
                  "startDate": "2020-01-01", "endDate": "2020-12-31", "timeScale": "daily"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_refusal_is_json_and_not_a_redirect_to_login(self):
        """
        A 302 to the login page would be followed by fetch() and then read as a
        successful 200 carrying HTML, which is why these use a JSON 403.
        """
        response = self.client.get(
            reverse("risk-chart-pathogen-meta"),
            {"plant": "lettuce", "pathogen": "salmonella", "nutsCode": "ZZ99"},
        )
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertIn("error", response.json())


class PathogenApiTimeScaleTests(TestCase):
    """
    timeScale was required and then never read: every request got daily rows.
    These cover the aggregation that now backs it.
    """

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import PathogenConcentrationRecord, UserProfile

        cls.user = get_user_model().objects.create_user(
            "scaler", password="x", first_name="Scale", last_name="Tester"
        )
        UserProfile.objects.update_or_create(user=cls.user, defaults={"role": "farmer"})

        rows = []
        # January 2020: value = day number, so the mean is unambiguous (16.0)
        # and a mean is distinguishable from a first/last/max pick.
        for day in range(1, 32):
            rows.append(PathogenConcentrationRecord(
                plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
                observed_on=date(2020, 1, day), pathogen_model_value=float(day),
                temperature_c=10.0, status=1,
            ))
        # February 2020 (29 days, leap): a flat 100.0 to keep the second bucket simple.
        for day in range(1, 30):
            rows.append(PathogenConcentrationRecord(
                plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
                observed_on=date(2020, 2, day), pathogen_model_value=100.0,
                temperature_c=20.0, status=1,
            ))
        PathogenConcentrationRecord.objects.bulk_create(rows)

    def _post(self, time_scale, start="2020-01-01", end="2020-02-29"):
        self.client.force_login(self.user)
        return self.client.post(
            reverse("risk-chart-pathogen-query"),
            data={"plant": "lettuce", "pathogen": "salmonella", "nutsCode": "ZZ99",
                  "startDate": start, "endDate": end, "timeScale": time_scale},
            content_type="application/json",
        )

    def test_daily_returns_every_stored_row(self):
        data = self._post("daily").json()
        self.assertEqual(data["time_scale"], "daily")
        self.assertEqual(data["row_count"], 60)
        self.assertEqual(len(data["rows"]), 60)

    def test_monthly_collapses_to_one_row_per_month_with_means(self):
        data = self._post("monthly").json()
        self.assertEqual(data["row_count"], 2)
        january, february = data["rows"]
        self.assertEqual(january["date"], "2020-01-01")
        self.assertEqual(january["pathogen_model_value"], 16.0)   # mean of 1..31
        self.assertEqual(january["temperature_c"], 10.0)
        self.assertEqual(january["days"], 31)
        self.assertEqual(february["date"], "2020-02-01")
        self.assertEqual(february["pathogen_model_value"], 100.0)
        self.assertEqual(february["days"], 29)

    def test_yearly_collapses_both_months_into_one_bucket(self):
        """Guards the GROUP BY: Meta.ordering joined in would give one row per day."""
        data = self._post("yearly").json()
        self.assertEqual(data["row_count"], 1)
        self.assertEqual(data["rows"][0]["date"], "2020-01-01")
        self.assertEqual(data["rows"][0]["days"], 60)

    def test_quarterly_and_weekly_are_accepted_and_reduce_the_payload(self):
        for scale, expected_max in (("weekly", 10), ("quarterly", 1)):
            with self.subTest(scale=scale):
                data = self._post(scale).json()
                self.assertEqual(data["time_scale"], scale)
                self.assertLessEqual(data["row_count"], expected_max)
                self.assertGreater(data["row_count"], 0)

    def test_aggregated_rows_keep_the_shape_the_charts_read(self):
        daily_keys = set(self._post("daily").json()["rows"][0])
        monthly = self._post("monthly").json()["rows"][0]
        for key in ("date", "crop", "pathogen", "pathogen_model_value",
                    "pathogen_model_unit", "temperature_c", "nuts_code"):
            self.assertIn(key, monthly, f"{key} missing from an aggregated row")
        self.assertTrue(daily_keys.issubset(set(monthly) | {"time", "period"}))

    def test_unknown_time_scale_is_refused(self):
        response = self._post("fortnightly")
        self.assertEqual(response.status_code, 400)
        self.assertIn("timeScale", response.json()["error"])

    def test_missing_time_scale_is_still_refused(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("risk-chart-pathogen-query"),
            data={"plant": "lettuce", "pathogen": "salmonella", "nutsCode": "ZZ99",
                  "startDate": "2020-01-01", "endDate": "2020-02-29"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("timeScale", response.json()["error"])


from unittest.mock import patch

from lumenix.services import outlook as outlook_service


class OutlookWindowRuleTests(SimpleTestCase):
    """Default windows from a run's years, and the rules on changed ones. Year pinned to 2026."""

    def windows(self, lo, hi, this_year=2026):
        return outlook_service.default_windows(lo, hi, this_year)

    def test_full_range_uses_the_named_periods(self):
        self.assertEqual(self.windows(1971, 2095), {
            "recent": (2006, 2025), "short": (2026, 2035), "medium": (2041, 2060), "long": (2076, 2095),
        })

    def test_narrower_future_is_split_into_equal_thirds(self):
        w = self.windows(2010, 2060)
        self.assertEqual(w["recent"], (2010, 2025), "recent past is clipped to the run's start")
        self.assertEqual((w["short"], w["medium"], w["long"]), ((2026, 2037), (2038, 2049), (2050, 2060)))

    def test_ten_to_fourteen_future_years_give_two_windows(self):
        w = self.windows(2000, 2037)
        self.assertEqual((w["short"], w["medium"], w["long"]), ((2026, 2031), (2032, 2037), None))

    def test_five_to_nine_future_years_give_one_window(self):
        w = self.windows(2000, 2032)
        self.assertEqual((w["short"], w["medium"], w["long"]), ((2026, 2032), None, None))

    def test_run_in_the_past_is_the_reference_for_the_years_after_it(self):
        reference = outlook_service.own_period(1991, 2020, 2026)
        self.assertEqual(reference, (1991, 2020))
        self.assertEqual(outlook_service.unavailable_reason(1991, 2020, 2026), "")
        # Horizons from the data after the run, which reaches 2095.
        self.assertEqual(outlook_service.default_windows(1991, 2095, 2026, reference), {
            "recent": (1991, 2020), "short": (2026, 2035), "medium": (2041, 2060), "long": (2076, 2095),
        })

    def test_run_reaching_just_past_this_year_is_cut_at_the_end_of_last_year(self):
        self.assertEqual(outlook_service.own_period(1991, 2028, 2026), (1991, 2025))

    def test_runs_holding_their_own_horizons_keep_the_recent_past(self):
        self.assertIsNone(outlook_service.own_period(1971, 2095, 2026))
        self.assertIsNone(outlook_service.own_period(2000, 2030, 2026), "five years from 2026 on is enough")

    def test_runs_too_short_on_both_sides_say_why(self):
        for lo, hi, expected in (
            (2016, 2019, "covers only 4 year(s), 2016–2019"),
            (2023, 2028, "at least 5 years before 2026 to compare the future with"),
            (2027, 2029, "at least 5 from 2026 on; duplicate the situation with a later end date"),
        ):
            with self.subTest(period=(lo, hi)):
                self.assertIsNone(outlook_service.own_period(lo, hi, 2026))
                self.assertIn(expected, outlook_service.unavailable_reason(lo, hi, 2026))

    def test_run_starting_in_the_future_has_no_recent_past(self):
        w = self.windows(2030, 2095)
        self.assertIsNone(w["recent"])
        self.assertEqual((w["short"], w["medium"], w["long"]), ((2030, 2051), (2052, 2073), (2074, 2095)))

    def test_named_periods_give_way_once_the_short_term_would_reach_mid_century(self):
        w = self.windows(1971, 2095, this_year=2033)
        self.assertEqual((w["short"], w["medium"], w["long"]), ((2033, 2053), (2054, 2074), (2075, 2095)))

    def test_available_runs_have_no_reason(self):
        self.assertEqual(outlook_service.unavailable_reason(1971, 2095, 2026), "")

    def test_changed_windows_are_validated(self):
        resolve = lambda overrides: outlook_service.resolve_windows(1971, 2095, 2026, overrides)
        cases = {
            "at least 5 years": {"short": (2026, 2028)},
            "ends before it starts": {"short": (2035, 2026)},
            "must lie within 1971–2095": {"long": (2080, 2099)},
            "must start after the short term ends (2035)": {"medium": (2030, 2050)},
        }
        for message, overrides in cases.items():
            with self.subTest(message=message):
                with self.assertRaisesMessage(outlook_service.OutlookError, message):
                    resolve(overrides)
        self.assertEqual(resolve({"short": (2026, 2030)})["short"], (2026, 2030))

    def test_changed_windows_of_a_past_run_name_its_period(self):
        resolve = lambda overrides: outlook_service.resolve_windows(1991, 2095, 2026, overrides, (1991, 2020))
        with self.assertRaisesMessage(outlook_service.OutlookError, "Short term must start after your period ends (2020)"):
            resolve({"short": (2015, 2025)})
        with self.assertRaisesMessage(outlook_service.OutlookError, "Your period must lie within 1991–2095"):
            resolve({"recent": (1971, 2010)})
        self.assertEqual(resolve({"recent": (1991, 2005)})["recent"], (1991, 2005))

    def test_query_parameters_need_both_ends_and_real_years(self):
        with self.assertRaisesMessage(outlook_service.OutlookError, "give both a start and an end year"):
            outlook_service.parse_overrides({"short_start": "2026"})
        with self.assertRaisesMessage(outlook_service.OutlookError, "between 1900 and 2100"):
            outlook_service.parse_overrides({"short_start": "20x6", "short_end": "2035"})
        self.assertEqual(outlook_service.parse_overrides({"long_start": "2070", "long_end": "2095"}),
                         {"long": (2070, 2095)})


class OutlookEndpointTests(TestCase):
    """
    The outlook against synthetic records with known answers: the index steps
    10 / 20 / 30 / 40 across the four default windows, temperature 12 / 13 / 14 / 15,
    and every July from 2026 on is 6 higher, so July is the month that rises most.
    """

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import AssessmentRun, Concept, PathogenConcentrationRecord, UserProfile, Vocabulary

        cls.user = get_user_model().objects.create_user("outlooker", password="x", first_name="Out", last_name="Look")
        UserProfile.objects.update_or_create(user=cls.user, defaults={"role": "farmer"})
        cls.other = get_user_model().objects.create_user("someone", password="x", first_name="Some", last_name="One")
        UserProfile.objects.update_or_create(user=cls.other, defaults={"role": "farmer"})

        vocab = Vocabulary.objects.create(id="plants")
        crop = Concept.objects.create(vocabulary=vocab, uri="https://example.org/vocab#concept/plant/lettuce")
        hazard = Concept.objects.create(vocabulary=vocab, uri="https://example.org/vocab#concept/pathogen/salmonella")

        def level(year):
            return 0 if year < 2026 else 1 if year <= 2040 else 2 if year <= 2075 else 3

        rows = []
        for year in range(2000, 2096):
            for month in range(1, 13):
                step = level(year)
                bump = 6.0 if (month == 7 and year >= 2026) else 0.0
                rows.append(PathogenConcentrationRecord(
                    plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
                    observed_on=date(year, month, 1), pathogen_model_value=1.0,
                    growth_potential_auc=10.0 * (step + 1) + bump, temperature_c=12.0 + step, status=1,
                ))
        PathogenConcentrationRecord.objects.bulk_create(rows)

        common = dict(user=cls.user, nuts2_code="ZZ99", nuts2_name="Testland", crop=crop, hazard=hazard,
                      resolution="yearly", run_status="completed", snapshot={})
        cls.full_run = AssessmentRun.objects.create(name="full", start_date=date(2000, 1, 1), end_date=date(2095, 12, 31), **common)
        cls.past_run = AssessmentRun.objects.create(name="past", start_date=date(2000, 1, 1), end_date=date(2019, 12, 31), **common)
        cls.short_run = AssessmentRun.objects.create(name="short", start_date=date(2016, 1, 1), end_date=date(2019, 12, 31), **common)

    def setUp(self):
        patcher = patch("lumenix.services.outlook.current_year", return_value=2026)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    def get(self, params=None, run=None):
        return self.client.get(reverse("assessment-outlook-data", args=[(run or self.full_run).id]), params or {})

    def test_default_windows_and_their_numbers(self):
        data = self.get().json()
        by_key = {w["key"]: w for w in data["windows"]}
        self.assertEqual([w["key"] for w in data["windows"]], ["recent", "short", "medium", "long"])
        self.assertEqual(data["range"], {"start": 2000, "end": 2095})
        self.assertEqual((by_key["short"]["start"], by_key["short"]["end"]), (2026, 2035))
        self.assertEqual(by_key["recent"]["mean"], 10.0)
        self.assertIsNone(by_key["recent"]["change"])
        # Eleven months at 20 and a July at 26.
        self.assertEqual(by_key["short"]["mean"], 20.5)
        self.assertEqual(by_key["short"]["change"]["mean_delta"], 10.5)
        self.assertEqual(by_key["short"]["change"]["mean_delta_pct"], 105.0)
        self.assertEqual(by_key["long"]["change"]["mean_delta"], 30.5)
        self.assertEqual(by_key["medium"]["change"]["temperature_delta_c"], 2.0)
        self.assertEqual(by_key["long"]["change"]["temperature_delta_c"], 3.0)
        self.assertEqual(by_key["short"]["change"]["largest_rise_month"], 7)
        self.assertEqual(by_key["short"]["change"]["months_rising"], 12)
        self.assertEqual(data["edited"], [])

    def test_single_year_spread_counts_complete_years(self):
        from lumenix.models import PathogenConcentrationRecord

        PathogenConcentrationRecord.objects.filter(observed_on__year=2010).update(growth_potential_auc=14.0)
        recent = self.get().json()["windows"][0]
        self.assertEqual(recent["spread"], {"low": 10.0, "low_year": 2006, "high": 14.0, "high_year": 2010, "years": 20})

    def test_changed_window_is_used_and_logged(self):
        from lumenix.models import UserEvent

        data = self.get({"short_start": "2026", "short_end": "2030"}).json()
        short = next(w for w in data["windows"] if w["key"] == "short")
        self.assertEqual((short["start"], short["end"]), (2026, 2030))
        self.assertEqual(data["edited"], ["short"])
        self.assertEqual(data["defaults"]["short"], [2026, 2035], "the defaults still travel for the reset hint")
        event = UserEvent.objects.get(event=UserEvent.Event.OUTLOOK_EDITED)
        self.assertEqual(event.payload, {"run_id": self.full_run.id, "windows": {"short": [2026, 2030]}})

    def test_invalid_window_is_refused_with_the_reason(self):
        for params, message in (
            ({"short_start": "2026", "short_end": "2027"}, "at least 5 years"),
            ({"medium_start": "2030", "medium_end": "2050"}, "must start after the short term ends (2035)"),
            ({"long_start": "2080", "long_end": "2099"}, "must lie within 2000–2095"),
            ({"short_start": "2026"}, "give both a start and an end year"),
        ):
            with self.subTest(params=params):
                resp = self.get(params)
                self.assertEqual(resp.status_code, 400)
                self.assertIn(message, resp.json()["error"])

    def test_default_view_is_frozen_with_the_run_and_edits_are_not(self):
        self.get()
        self.get({"short_start": "2026", "short_end": "2030"})
        self.full_run.refresh_from_db()
        keys = [k for k in (self.full_run.snapshot.get("derived") or {}) if k.startswith("outlook:")]
        self.assertEqual(len(keys), 1, "only the default view is cached")

    def test_past_run_is_compared_with_the_years_after_it(self):
        data = self.get(run=self.past_run).json()
        by_key = {w["key"]: w for w in data["windows"]}
        self.assertEqual(data["own_period"], [2000, 2019])
        self.assertEqual(data["range"], {"start": 2000, "end": 2095})
        self.assertEqual({k: (w["start"], w["end"]) for k, w in by_key.items()}, {
            "recent": (2000, 2019), "short": (2026, 2035), "medium": (2041, 2060), "long": (2076, 2095),
        })
        self.assertEqual(by_key["recent"]["label"], "Your period")
        self.assertEqual(by_key["recent"]["mean"], 10.0)
        self.assertEqual(by_key["short"]["change"]["mean_delta"], 10.5)
        self.assertEqual(by_key["short"]["change"]["against"], {"start": 2000, "end": 2019})
        self.assertEqual(by_key["long"]["change"]["temperature_delta_c"], 3.0)
        self.assertIsNone(self.get().json()["own_period"], "a run reaching 2095 keeps the recent past")

    def test_past_run_windows_can_be_changed_up_to_the_end_of_the_data(self):
        resp = self.get({"long_start": "2080", "long_end": "2099"}, run=self.past_run)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("must lie within 2000–2095", resp.json()["error"])
        data = self.get({"recent_start": "2005", "recent_end": "2014"}, run=self.past_run).json()
        self.assertEqual(data["edited"], ["recent"])
        self.assertEqual(data["windows"][0]["start"], 2005)

    def test_own_period_spanning_the_seam_is_flagged(self):
        """A 2000-2019 run's own period straddles 2006; the recent past of a long run does not."""
        self.assertTrue(self.get(run=self.past_run).json()["crosses_seam"])
        self.assertFalse(self.get(run=self.full_run).json()["crosses_seam"])

    def test_run_too_short_for_an_outlook_is_refused(self):
        resp = self.get(run=self.short_run)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("covers only 4 year(s), 2016–2019", resp.json()["error"])

    def test_only_the_owner_can_read_it(self):
        self.client.force_login(self.other)
        self.assertEqual(self.get().status_code, 404)
        self.client.logout()
        self.assertEqual(self.get().status_code, 302)

    def test_outlook_page_renders_and_is_logged(self):
        from lumenix.models import UserEvent

        resp = self.client.get(reverse("assessment-outlook", args=[self.full_run.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Seasonal profile per window")
        self.assertContains(resp, reverse("assessment-outlook-data", args=[self.full_run.id]))
        self.assertTrue(UserEvent.objects.filter(event=UserEvent.Event.OUTLOOK_VIEWED, payload__run_id=self.full_run.id).exists())

    def test_outlook_page_of_a_past_run_names_its_period(self):
        resp = self.client.get(reverse("assessment-outlook", args=[self.past_run.id]))
        self.assertContains(resp, "this run's period, 2000–2019, compared with the short, medium and long term after it")
        self.assertContains(resp, "Seasonal profile per window")

    def test_outlook_page_explains_a_run_too_short_for_one(self):
        resp = self.client.get(reverse("assessment-outlook", args=[self.short_run.id]))
        self.assertContains(resp, "No outlook for this run.")
        self.assertContains(resp, "covers only 4 year(s), 2016–2019")
        self.assertNotContains(resp, "Seasonal profile per window")

    def test_outcome_page_links_to_the_outlook_or_says_why_not(self):
        for run in (self.full_run, self.past_run):
            with self.subTest(run=run.name):
                page = self.client.get(reverse("assessment-outcome", args=[run.id]))
                self.assertContains(page, f'href="{reverse("assessment-outlook", args=[run.id])}"')
        short = self.client.get(reverse("assessment-outcome", args=[self.short_run.id]))
        self.assertNotContains(short, f'href="{reverse("assessment-outlook", args=[self.short_run.id])}"')
        self.assertContains(short, "covers only 4 year(s), 2016–2019")


class OutcomePageWithoutProvenanceTests(TestCase):
    """
    A run whose records carry no provenance - every "no data" run, since its
    query is empty - stores provenance as {}. The outcome page passes
    provenance.model_title as a filter argument, and Django raises on a missing
    filter argument rather than rendering it blank, so the page was a 500.
    """

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import AssessmentRun, Concept, UserProfile, Vocabulary

        cls.user = get_user_model().objects.create_user("nodata", password="x", first_name="No", last_name="Data")
        UserProfile.objects.update_or_create(user=cls.user, defaults={"role": "farmer"})
        vocab = Vocabulary.objects.create(id="plants")
        crop = Concept.objects.create(vocabulary=vocab, uri="https://example.org/vocab#concept/plant/lettuce")
        hazard = Concept.objects.create(vocabulary=vocab, uri="https://example.org/vocab#concept/pathogen/salmonella")
        cls.empty = AssessmentRun.objects.create(
            user=cls.user, name="nothing here", nuts2_code="ZZ00", nuts2_name="Nowhere",
            crop=crop, hazard=hazard, start_date=date(2000, 1, 1), end_date=date(2050, 12, 31),
            resolution="yearly", run_status="no_data", snapshot={},
        )

    def test_no_data_run_outcome_page_renders(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("assessment-outcome", args=[self.empty.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "No data is available for these inputs.")


# ---------------------------------------------------------------------------
# Audit fixes, December 2026: admin permissions, sync locks, sync state.
# ---------------------------------------------------------------------------

from unittest.mock import patch as _patch

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.test import RequestFactory
from django.utils import timezone



def _staff_user(username, *perm_codenames):
    """An active staff member with complete names (the profile middleware
    redirects anyone else) and exactly the given lumenix permissions."""
    user = get_user_model().objects.create_user(
        username, password="x", first_name="Staff", last_name="Member", is_staff=True,
    )
    if perm_codenames:
        user.user_permissions.set(
            Permission.objects.filter(content_type__app_label="lumenix", codename__in=perm_codenames)
        )
    return user


@override_settings(CACHES=LOCMEM_CACHE)
class AdminCustomPagePermissionTests(TestCase):
    """
    The custom admin pages sit behind admin_view, which only checks "is staff".
    Each must also require the model permissions its action needs.
    """

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_staff_without_permissions_is_refused_everywhere(self):
        self.client.force_login(_staff_user("nobody"))
        refused = [
            ("get", reverse("admin:pathogen-bulk-delete")),
            ("post", reverse("admin:pathogen-bulk-delete")),
            ("get", reverse("admin:pathogen-bulk-generate")),
            ("post", reverse("admin:sync-pathogen")),
            ("post", reverse("admin:sync-vocabulary-plants")),
            ("post", reverse("admin:sync-nuts-2")),
            ("post", reverse("admin:sync-models")),
        ]
        for method, url in refused:
            with self.subTest(url=url, method=method):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 403)

    def test_staff_with_delete_permissions_reaches_the_bulk_delete_page(self):
        self.client.force_login(_staff_user(
            "deleter", "delete_pathogenconcentrationrecord", "delete_pathogenqueryspec",
        ))
        response = self.client.get(reverse("admin:pathogen-bulk-delete"))
        self.assertEqual(response.status_code, 200)

    def test_sync_actions_need_change_permission(self):
        from lumenix.admin import PathogenQuerySpecAdmin
        from lumenix.models import PathogenQuerySpec

        model_admin = PathogenQuerySpecAdmin(PathogenQuerySpec, admin.site)
        request = RequestFactory().get("/")
        request.user = _staff_user("viewer", "view_pathogenqueryspec")
        self.assertEqual(
            set(model_admin.get_actions(request)) & {"sync_selected_specs", "activate_selected_specs", "park_selected_specs"},
            set(),
        )
        request.user = _staff_user("changer", "view_pathogenqueryspec", "change_pathogenqueryspec")
        self.assertTrue({"sync_selected_specs", "activate_selected_specs", "park_selected_specs"} <= set(model_admin.get_actions(request)))


@override_settings(CACHES=LOCMEM_CACHE)
class BulkDeleteConfirmationTests(TestCase):
    """Nothing is deleted on the first POST; blank filters need an explicit box."""

    def setUp(self):
        from django.core.cache import cache
        from lumenix.models import NutsRegion, PathogenConcentrationRecord, PathogenQuerySpec

        cache.clear()
        self.client.force_login(_staff_user(
            "deleter", "delete_pathogenconcentrationrecord", "delete_pathogenqueryspec",
        ))
        # The form only accepts region codes that exist in the synced NUTS table.
        NutsRegion.objects.create(iri="http://data.europa.eu/nuts/code/ZZ99", notation="ZZ99", level=2, pref_label="Testland")
        self.spec = PathogenQuerySpec.objects.create(
            name="s", plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2000, 12, 31),
            last_synced_at=timezone.now(),
        )
        PathogenConcentrationRecord.objects.create(
            plant="lettuce", pathogen="salmonella", nuts_code="ZZ99", observed_on=date(2000, 6, 1),
        )
        self.url = reverse("admin:pathogen-bulk-delete")
        self.filters = {"plant": "", "pathogen": "", "nuts_code": "ZZ99", "start_date": "", "end_date": "",
                        "delete_target": "records", "confirm_delete": "on"}

    def _count(self):
        from lumenix.models import PathogenConcentrationRecord
        return PathogenConcentrationRecord.objects.count()

    def test_first_post_only_previews(self):
        response = self.client.post(self.url, self.filters)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Yes, delete")
        self.assertContains(response, 'name="confirmed" value="1"')
        self.assertEqual(self._count(), 1)

    def test_confirmed_post_deletes_and_marks_the_spec_for_resync(self):
        response = self.client.post(self.url, {**self.filters, "confirmed": "1"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._count(), 0)
        self.spec.refresh_from_db()
        self.assertIsNone(self.spec.last_synced_at)

    def test_blank_filters_need_the_delete_everything_box(self):
        blank = {**self.filters, "nuts_code": ""}
        response = self.client.post(self.url, {**blank, "confirmed": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No filters are set")
        self.assertEqual(self._count(), 1)

        response = self.client.post(self.url, {**blank, "delete_everything": "on", "confirmed": "1"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._count(), 0)


@override_settings(CACHES=LOCMEM_CACHE)
class SyncBatchTaskTests(TestCase):
    """A deleted or failing spec is skipped; the rest of the batch still runs."""

    def setUp(self):
        from django.core.cache import cache
        from lumenix.models import PathogenQuerySpec

        cache.clear()
        common = dict(plant="lettuce", pathogen="salmonella", start_date=date(2000, 1, 1), end_date=date(2000, 1, 31))
        self.active = PathogenQuerySpec.objects.create(name="a", nuts_code="ZZ01", **common)
        self.parked = PathogenQuerySpec.objects.create(name="p", nuts_code="ZZ02", status=0, **common)
        self.deleted = PathogenQuerySpec.objects.create(name="d", nuts_code="ZZ03", status=2, **common)

    def test_batch_skips_missing_specs_and_keeps_going(self):
        from django.core.cache import cache
        from lumenix.tasks import sync_pathogen_query_specs_batch_task

        cache.set("lock", "Pathogen dataset sync", 60)
        calls = []

        def fake_sync(spec):
            calls.append(spec.pk)
            if spec.pk == self.parked.pk:
                raise RuntimeError("upstream exploded")
            return {"successful_chunks": 1}

        with _patch("lumenix.tasks.sync_pathogen_query_spec", side_effect=fake_sync):
            result = sync_pathogen_query_specs_batch_task(
                [self.deleted.pk, 999999, self.parked.pk, self.active.pk], lock_key="lock"
            )

        # The parked spec is synced once (as the admin promises); deleted and
        # unknown ids are skipped; the failure does not stop the active spec.
        self.assertEqual(calls, [self.parked.pk, self.active.pk])
        self.assertEqual(result["processed_specs"], 4)
        self.assertEqual([r.get("skipped") for r in result["results"][:2]], ["deleted", "deleted"])
        self.assertIn("error", result["results"][2]["result"])
        self.assertEqual(result["results"][3]["result"], {"successful_chunks": 1})
        self.assertIsNone(cache.get("lock"))

    def test_single_task_tolerates_a_deleted_spec(self):
        from django.core.cache import cache
        from lumenix.tasks import sync_pathogen_query_spec_task

        cache.set("lock", "x", 60)
        with _patch("lumenix.tasks.sync_pathogen_query_spec") as sync:
            result = sync_pathogen_query_spec_task(self.deleted.pk, lock_key="lock")
        sync.assert_not_called()
        self.assertEqual(result["skipped"], "deleted")
        self.assertIsNone(cache.get("lock"))


@override_settings(CACHES=LOCMEM_CACHE)
class WorkerShutdownLockTests(SimpleTestCase):
    """Stopping the worker releases a pathogen batch's lock, and only that one."""

    def test_releases_the_pathogen_batch_lock(self):
        from django.core.cache import cache
        from config.celery import release_pathogen_sync_lock
        from lumenix.tasks import ADMIN_SYNC_LOCK_KEY, ADMIN_SYNC_PATHOGEN_LABEL, PATHOGEN_AUTO_SYNC_LOCK_KEY

        cache.clear()
        cache.set(PATHOGEN_AUTO_SYNC_LOCK_KEY, "running", 600)
        cache.set(ADMIN_SYNC_LOCK_KEY, ADMIN_SYNC_PATHOGEN_LABEL, 600)
        release_pathogen_sync_lock()
        self.assertIsNone(cache.get(PATHOGEN_AUTO_SYNC_LOCK_KEY))
        self.assertIsNone(cache.get(ADMIN_SYNC_LOCK_KEY))

    def test_leaves_a_web_process_sync_lock_alone(self):
        from django.core.cache import cache
        from config.celery import release_pathogen_sync_lock
        from lumenix.tasks import ADMIN_SYNC_LOCK_KEY

        cache.clear()
        cache.set(ADMIN_SYNC_LOCK_KEY, "Vocabulary sync", 600)
        release_pathogen_sync_lock()
        self.assertEqual(cache.get(ADMIN_SYNC_LOCK_KEY), "Vocabulary sync")


class SpecSyncStateTests(TestCase):
    """A spec whose scope or records change is no longer "Synced"."""

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import Concept, NutsRegion, PathogenQuerySpec, Vocabulary

        plants = Vocabulary.objects.create(id="plants")
        pathogens = Vocabulary.objects.create(id="pathogens")
        Concept.objects.create(
            vocabulary=plants, uri="https://example.org/vocab#concept/plant/lettuce",
            pref_label={"en": "Lettuce"}, ambrosia_supported=True,
        )
        Concept.objects.create(
            vocabulary=pathogens, uri="https://example.org/vocab#concept/pathogen/salmonella",
            pref_label={"en": "Salmonella"}, ambrosia_supported=True,
        )
        NutsRegion.objects.create(iri="http://data.europa.eu/nuts/code/ZZ99", notation="ZZ99", level=2, pref_label="Testland")
        cls.spec = PathogenQuerySpec.objects.create(
            name="s", plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2000, 12, 31),
            last_synced_at=timezone.now(),
        )

    def _admin_form(self, **changes):
        """The form exactly as the change page builds it: read-only fields excluded."""
        from lumenix.admin import PathogenQuerySpecAdmin
        from lumenix.models import PathogenQuerySpec

        request = RequestFactory().get("/")
        request.user = _staff_user(f"editor-{len(changes)}", "change_pathogenqueryspec")
        form_class = PathogenQuerySpecAdmin(PathogenQuerySpec, admin.site).get_form(request, self.spec, change=True)
        data = {
            "status": "1", "plant": "lettuce", "pathogen": "salmonella", "nuts_code": "ZZ99",
            "start_date": "2000-01-01", "end_date": "2000-12-31", "time_scale": "daily",
        }
        data.update(changes)
        return form_class(data, instance=self.spec)

    def test_changing_the_range_resets_the_sync_state(self):
        form = self._admin_form(end_date="2005-12-31")
        self.assertTrue(form.is_valid(), form.errors)
        spec = form.save()
        self.assertIsNone(spec.last_synced_at)

    def test_changing_only_the_status_keeps_it(self):
        form = self._admin_form(status="0")
        self.assertTrue(form.is_valid(), form.errors)
        spec = form.save()
        self.assertIsNotNone(spec.last_synced_at)

    def test_deleting_records_resets_overlapping_specs_only(self):
        from lumenix.admin import _mark_specs_unsynced
        from lumenix.models import PathogenConcentrationRecord, PathogenQuerySpec

        other = PathogenQuerySpec.objects.create(
            name="later", plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
            start_date=date(2010, 1, 1), end_date=date(2010, 12, 31), last_synced_at=timezone.now(),
        )
        PathogenConcentrationRecord.objects.create(
            plant="lettuce", pathogen="salmonella", nuts_code="ZZ99", observed_on=date(2000, 6, 1),
        )
        reset = _mark_specs_unsynced(PathogenConcentrationRecord.objects.all())
        self.assertEqual(reset, 1)
        self.spec.refresh_from_db()
        other.refresh_from_db()
        self.assertIsNone(self.spec.last_synced_at)
        self.assertIsNotNone(other.last_synced_at)


@override_settings(CACHES=LOCMEM_CACHE)
class LoginThresholdSettingsTests(SimpleTestCase):
    """The per-IP login limits read their thresholds from settings."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.request = RequestFactory().post("/accounts/login/", REMOTE_ADDR="203.0.113.7")

    def test_challenge_burst_is_configurable(self):
        from lumenix.security import register_attempt, should_require_challenge

        for _ in range(3):
            register_attempt(self.request)
        self.assertFalse(should_require_challenge(self.request))          # default is 10
        with override_settings(LOGIN_CHALLENGE_BURST_PER_MINUTE=3):
            self.assertTrue(should_require_challenge(self.request))

    def test_ip_lock_threshold_is_configurable(self):
        from lumenix.security import is_locked, record_failure

        with override_settings(LOGIN_IP_LOCK_FAILURES=2):
            record_failure(self.request)
            self.assertFalse(is_locked(self.request))
            record_failure(self.request)
            self.assertTrue(is_locked(self.request))


class AllauthRateLimitSettingsTests(SimpleTestCase):
    def test_per_ip_parts_follow_the_env_knobs(self):
        from django.conf import settings as dj_settings

        limits = dj_settings.ACCOUNT_RATE_LIMITS
        self.assertTrue(limits["login_failed"].endswith("5/5m/key"))
        self.assertIn("login", limits)

    def test_the_proxy_in_front_of_the_app_is_declared(self):
        from django.conf import settings as dj_settings

        self.assertEqual(dj_settings.ALLAUTH_TRUSTED_PROXY_COUNT, 1 if dj_settings.RUNNING_IN_DOCKER else 0)


@override_settings(
    CACHES=LOCMEM_CACHE,
    ALLAUTH_TRUSTED_PROXY_COUNT=1,
    ACCOUNT_RATE_LIMITS={"login_failed": "3/m/ip"},
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class LoginLimitBehindProxyTests(TestCase):
    """Behind the proxy every request has the same REMOTE_ADDR; the limit must follow the visitor."""

    def _login(self, email, password, visitor):
        return self.client.post(
            "/accounts/login/", {"login": email, "password": password},
            REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR=visitor,
        )

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        get_user_model().objects.create_user("real", email="real@example.org", password="right-pass")

    def test_other_visitors_failures_do_not_block_a_login(self):
        for n in range(4):
            self._login(f"guess{n}@example.org", "wrong", visitor=f"203.0.113.{n}")
        self.assertEqual(self._login("real@example.org", "right-pass", visitor="198.51.100.7").status_code, 302)

    def test_one_visitor_is_still_limited(self):
        for n in range(4):
            self._login(f"guess{n}@example.org", "wrong", visitor="203.0.113.1")
        self.assertEqual(self._login("real@example.org", "right-pass", visitor="203.0.113.1").status_code, 200)


# ---------------------------------------------------------------------------
# Audit "should fix" items, December 2026.
# ---------------------------------------------------------------------------


@override_settings(CACHES=LOCMEM_CACHE)
class LoginChallengeOrderTests(TestCase):
    """The bot checks run before the password is tried, so a wrong puzzle answer
    never reveals whether the password itself was right."""

    def _post(self, answer):
        from django.contrib.sessions.middleware import SessionMiddleware
        from lumenix.forms import SecureLoginForm

        request = RequestFactory().post("/accounts/login/", REMOTE_ADDR="203.0.113.9")
        SessionMiddleware(lambda r: None).process_request(request)
        request.session["login_challenge"] = {"question": "2 + 2", "answer": 4}
        data = {"login": "alice@example.org", "password": "correct-horse", "challenge_answer": answer}
        return SecureLoginForm(data=data, request=request)

    def test_wrong_answer_is_refused_before_the_password_is_checked(self):
        from django.core.cache import cache
        cache.clear()
        # Threshold 0 means the challenge is always required.
        with override_settings(LOGIN_CHALLENGE_IP_FAILURES=0), \
                _patch("allauth.account.forms.LoginForm.clean") as upstream_clean:
            form = self._post("5")
            self.assertFalse(form.is_valid())
        upstream_clean.assert_not_called()
        self.assertIn("Security verification failed", str(form.errors))

    def test_right_answer_lets_the_password_check_run(self):
        from django.core.cache import cache
        cache.clear()
        with override_settings(LOGIN_CHALLENGE_IP_FAILURES=0), \
                _patch("allauth.account.forms.LoginForm.clean", return_value={"login": "alice@example.org"}) as upstream_clean:
            form = self._post("4")
            form.is_valid()
        upstream_clean.assert_called_once()


class DerivedCacheMergeTests(TestCase):
    """Two requests storing different derived datasets keep both."""

    def test_parallel_stores_do_not_overwrite_each_other(self):
        from lumenix.models import AssessmentRun
        from lumenix.views.assessment import _cached_derived

        user = get_user_model().objects.create_user("cache", password="x")
        run = AssessmentRun.objects.create(
            user=user, name="t", start_date=date(2000, 1, 1), end_date=date(2010, 12, 31), snapshot={},
        )
        other_request = AssessmentRun.objects.get(pk=run.pk)  # the same run as a parallel request sees it

        self.assertEqual(_cached_derived(run, "seasonal", lambda: {"rows": [1]}), {"rows": [1]})
        self.assertEqual(_cached_derived(other_request, "geographic", lambda: {"values": {}}), {"values": {}})

        stored = AssessmentRun.objects.get(pk=run.pk).snapshot["derived"]
        self.assertEqual(set(stored), {"seasonal", "geographic"})
        # Already cached: compute must not run again.
        self.assertEqual(_cached_derived(run, "seasonal", lambda: self.fail("recomputed")), {"rows": [1]})


@override_settings(CACHES=LOCMEM_CACHE)
class SharedMapTests(SimpleTestCase):
    """A room clicking together starts one calculation, not one per person."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()

    def test_simultaneous_requests_wait_for_the_first(self):
        import time
        from concurrent.futures import ThreadPoolExecutor

        from lumenix.models import AssessmentRun
        from lumenix.views.assessment import _shared_map

        calls = []

        def slow():
            calls.append(1)
            time.sleep(0.5)
            return {"NL22": 1}

        with ThreadPoolExecutor(8) as room:
            results = list(room.map(lambda _i: _shared_map(AssessmentRun(), "geographic", slow), range(8)))
        self.assertEqual(results, [{"NL22": 1}] * 8)
        self.assertEqual(len(calls), 1)

    def test_a_failed_calculation_does_not_block_the_next_one(self):
        from lumenix.models import AssessmentRun
        from lumenix.views.assessment import _shared_map

        def broken():
            raise RuntimeError("database went away")

        with self.assertRaises(RuntimeError):
            _shared_map(AssessmentRun(), "geographic", broken)
        with _patch("lumenix.views.assessment.time.sleep", side_effect=AssertionError("waited for a dead lock")):
            self.assertEqual(_shared_map(AssessmentRun(), "geographic", dict), {})


class AmbraRunContextTests(TestCase):
    """The V2 Ambra context carries the user's view so the answer is role-adapted."""

    def test_context_names_the_users_view_mode(self):
        from lumenix.models import AssessmentRun, DashboardViewMode, UserProfile
        from lumenix.views.ambra import _run_context

        user = get_user_model().objects.create_user("ambra", password="x")
        mode = DashboardViewMode.objects.create(code="producer", label="Producer View")
        UserProfile.objects.update_or_create(user=user, defaults={"role": "farmer", "dashboard_mode": mode})
        run = AssessmentRun.objects.create(
            user=user, name="t", start_date=date(2000, 1, 1), end_date=date(2010, 12, 31), snapshot={},
        )
        # As a request sees it: the signal that created the profile cached a
        # pre-mode copy on this test's user object, which a fresh load drops.
        context = _run_context(AssessmentRun.objects.get(pk=run.pk))
        self.assertEqual(context["dashboard_view_code"], "producer")
        self.assertEqual(context["dashboard_view_label"], "Producer View")

    def test_context_survives_a_user_without_a_profile(self):
        from lumenix.models import AssessmentRun, UserProfile
        from lumenix.views.ambra import _run_context

        user = get_user_model().objects.create_user("bare", password="x")
        UserProfile.objects.filter(user=user).delete()
        run = AssessmentRun.objects.create(
            user=user, name="t", start_date=date(2000, 1, 1), end_date=date(2010, 12, 31), snapshot={},
        )
        self.assertEqual(_run_context(run)["dashboard_view_code"], "")


@override_settings(
    CACHES=LOCMEM_CACHE, SCW_AI_BASE_URL="https://ai.example.org/v1", SCW_SECRET_KEY="test",
    AMBRA_QUESTIONS_PER_MINUTE=2, AMBRA_QUESTIONS_PER_DAY=3,
)
class AmbraQuestionLimitTests(TestCase):
    """Each question costs money and holds a request slot, so each user gets a limited number."""

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import AssessmentRun, DashboardChart, UserProfile
        from lumenix.views.ambra import CHART_FOR_AMBRA

        DashboardChart.objects.get_or_create(
            identifier=CHART_FOR_AMBRA, defaults={"label": "C2", "template_name": "x.html", "page_code": "risk"},
        )
        cls.runs = []
        for name in ("asks-a-lot", "asks-once"):
            user = get_user_model().objects.create_user(name, password="x", first_name="A", last_name="B")
            UserProfile.objects.update_or_create(user=user, defaults={"role": "farmer"})
            cls.runs.append(AssessmentRun.objects.create(
                user=user, name="t", start_date=date(2000, 1, 1), end_date=date(2000, 12, 31),
                snapshot={"series": [{"date": "2000-01-01", "value": 1.0}]},
            ))

    def setUp(self):
        from django.core.cache import cache

        cache.clear()

    def ask(self, run, at):
        """(status, text, whether the AI was called) for one question at a local time."""
        from datetime import datetime

        import requests

        self.client.force_login(run.user)
        with (
            _patch("lumenix.views.chart_ai.timezone.localtime", return_value=datetime.fromisoformat(at)),
            _patch("lumenix.views.chart_ai.requests.post", side_effect=requests.ConnectionError) as post,
        ):
            response = self.client.post(
                reverse("assessment-ambra-ask", args=[run.id]), data='{"question": "peak?"}', content_type="application/json",
            )
            body = b"".join(response.streaming_content) if response.streaming else response.content
        return response.status_code, body.decode(), post.called

    def test_limits_per_minute_and_per_day(self):
        from lumenix.models import AmbraMessage

        run, other = self.runs
        self.assertEqual(self.ask(run, "2026-12-26T10:00:01")[0], 200)
        self.assertEqual(self.ask(run, "2026-12-26T10:00:02")[0], 200)
        status, text, called = self.ask(run, "2026-12-26T10:00:03")
        self.assertEqual((status, called), (429, False))
        self.assertIn("wait a minute", text)

        # The refused question did not use up the day: one of three is left.
        self.assertEqual(self.ask(run, "2026-12-26T10:01:00")[0], 200)
        status, text, called = self.ask(run, "2026-12-26T18:00:00")
        self.assertEqual((status, called), (429, False))
        self.assertIn("your 3 Ambra questions for today", text)
        self.assertEqual(AmbraMessage.objects.filter(run=run).count(), 3)   # refused questions are not kept

        self.assertEqual(self.ask(other, "2026-12-26T18:00:00")[0], 200)    # somebody else is not affected
        self.assertEqual(self.ask(run, "2026-12-27T00:00:00")[0], 200)      # and midnight starts a new day

    @override_settings(AMBRA_QUESTIONS_PER_MINUTE=0, AMBRA_QUESTIONS_PER_DAY=0)
    def test_zero_means_no_limit(self):
        self.assertEqual({self.ask(self.runs[0], "2026-12-26T10:00:00")[0] for _ in range(6)}, {200})


@override_settings(CACHES=LOCMEM_CACHE, SCW_AI_BASE_URL="https://ai.example.org/v1", SCW_SECRET_KEY="test")
class AmbraLongSeriesTests(TestCase):
    """The model reads a sample of a long run, but its figures cover every point."""

    def test_stats_cover_all_points_and_the_sample_spans_the_run(self):
        import json
        import requests
        from lumenix.models import AssessmentRun, DashboardChart, UserProfile
        from lumenix.views.ambra import CHART_FOR_AMBRA
        from lumenix.views.chart_ai import MAX_POINTS_SENT

        # Added by hand in admin on the real databases; no migration seeds it.
        DashboardChart.objects.get_or_create(
            identifier=CHART_FOR_AMBRA, defaults={"label": "C2", "template_name": "x.html", "page_code": "risk"},
        )
        user = get_user_model().objects.create_user("long", password="x", first_name="L", last_name="R")
        UserProfile.objects.update_or_create(user=user, defaults={"role": "farmer"})
        series = [{"date": f"{1971 + i // 12}-{i % 12 + 1:02d}-01", "value": 1.0, "temperature_c": 5.0} for i in range(1500)]
        series[1400]["value"] = 99.0   # after the first 500 points, and not one of the sampled ones
        run = AssessmentRun.objects.create(
            user=user, name="t", start_date=date(1971, 1, 1), end_date=date(2095, 12, 31), snapshot={"series": series},
        )
        self.client.force_login(user)
        with _patch("lumenix.views.chart_ai.requests.post", side_effect=requests.ConnectionError) as post:
            response = self.client.post(
                reverse("assessment-ambra-ask", args=[run.id]), data='{"question": "peak?"}', content_type="application/json",
            )
            b"".join(response.streaming_content)

        prompt = post.call_args.kwargs["json"]["messages"][1]["content"]
        stats = json.loads(prompt.split("Chart stats:\n")[1].split("\n\n")[0])
        self.assertEqual(stats["point_count"], 1500)
        self.assertEqual(stats["numeric_fields"]["value"]["max"], 99.0)
        self.assertEqual(stats["numeric_fields"]["value"]["max_date"], series[1400]["date"])
        self.assertIn(f"{MAX_POINTS_SENT} evenly spaced points out of 1500", prompt)
        sent = json.loads(prompt.split("Chart points (JSON array")[1].split(":\n", 1)[1].split("\n\n")[0])
        self.assertEqual(len(sent), MAX_POINTS_SENT)
        self.assertEqual((sent[0]["date"], sent[-1]["date"]), (series[0]["date"], series[-1]["date"]))

    def test_a_short_series_is_sent_whole(self):
        from lumenix.views.chart_ai import MAX_POINTS_SENT, _sample_points

        points = [{"value": i} for i in range(MAX_POINTS_SENT)]
        self.assertEqual(_sample_points(points), points)


class OutcomeSnapshotEmbeddingTests(TestCase):
    """The snapshot reaches the page through json_script, never as raw JSON in a script tag."""

    def test_snapshot_is_embedded_safely(self):
        from lumenix.models import AssessmentRun, UserProfile

        user = get_user_model().objects.create_user("embed", password="x", first_name="E", last_name="M")
        UserProfile.objects.update_or_create(user=user, defaults={"role": "farmer"})
        run = AssessmentRun.objects.create(
            user=user, name="t", nuts2_code="ZZ00", start_date=date(2000, 1, 1), end_date=date(2050, 12, 31),
            run_status="no_data",
            snapshot={"provenance": {"model_title": "</script><script>alert(1)</script>"}},
        )
        self.client.force_login(user)
        response = self.client.get(reverse("assessment-outcome", args=[run.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="run-snapshot"')
        self.assertNotContains(response, "</script><script>alert(1)")


class SyncLookupOnceTests(TestCase):
    """The evaluation window is looked up once per spec, not once per stored day."""

    def test_t_eval_is_read_once(self):
        from lumenix.models import PathogenQuerySpec
        from lumenix.services import pathogen_query

        spec = PathogenQuerySpec.objects.create(
            name="s", plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2000, 1, 3),
        )
        curve = [[0, 4.0], [24, 5.0], [48, 6.0], [72, 6.5]]
        payload = {
            "request": {"plant": "lettuce", "pathogen": "salmonella", "nutsCode": "ZZ99"},
            "provenance": {"model_id": "m", "model_title": "Model", "variable_name": "T", "fetched_at": 1},
            "results": [{"time": f"2000-01-0{d}", "outcome": curve, "variable": 10.0} for d in (1, 2, 3)],
        }
        with _patch.object(pathogen_query, "fetch_pathogen_concentration", return_value=payload), \
                _patch.object(pathogen_query, "_t_eval_hours", return_value=48.0) as t_eval, \
                _patch.object(pathogen_query.time, "sleep"):
            result = pathogen_query.sync_pathogen_query_spec(spec)

        self.assertEqual(result["created"], 3)
        self.assertEqual(t_eval.call_count, 1)
        spec.refresh_from_db()
        self.assertIsNotNone(spec.last_synced_at)


class AssessmentFormPrefillTests(TestCase):
    """A prefilled form edits a situation in place only when it was reopened on purpose."""

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import SavedSituation, UserProfile

        cls.user = get_user_model().objects.create_user("prefill", password="x", first_name="P", last_name="F")
        UserProfile.objects.update_or_create(user=cls.user, defaults={"role": "farmer"})
        cls.situation = SavedSituation.objects.create(
            user=cls.user, name="Last used", nuts2_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2010, 12, 31),
        )

    def test_plain_form_does_not_carry_the_last_situation_id(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("assessment-new"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"]["name"], "Last used")   # prefilled for convenience
        self.assertEqual(response.context["form"]["situation_id"], "")   # but saved as a new one
        self.assertEqual(response.context["form"]["save"], "")

    def test_reopened_situation_is_edited_in_place(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("assessment-new") + f"?situation={self.situation.id}")
        self.assertEqual(response.context["form"]["situation_id"], self.situation.id)
        self.assertEqual(response.context["form"]["save"], "on")

    def test_a_crop_that_is_not_a_number_is_a_form_error(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("assessment-new"), {"crop": "abc", "hazard": "9" * 5000})
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual({"crop", "hazard"}, set(response.context["errors"]))

    def test_a_link_to_a_deleted_situation_does_not_edit_another_one(self):
        from lumenix.models import SavedSituation

        deleted = SavedSituation.objects.create(
            user=self.user, name="Deleted", nuts2_code="ZZ99", start_date=date(2000, 1, 1), end_date=date(2010, 12, 31),
        )
        deleted.soft_delete()
        self.client.force_login(self.user)
        response = self.client.get(reverse("assessment-new") + f"?situation={deleted.id}")
        self.assertEqual(response.context["form"]["name"], "Last used")
        self.assertEqual(response.context["form"]["situation_id"], "")
        self.assertEqual(response.context["form"]["save"], "")


class HistoryPageTests(TestCase):
    """Saved situations and the run history are separate pages."""

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import AssessmentRun, SavedSituation, UserProfile

        cls.user = get_user_model().objects.create_user("hist", password="x", first_name="H", last_name="I")
        UserProfile.objects.update_or_create(user=cls.user, defaults={"role": "farmer"})
        cls.situation = SavedSituation.objects.create(
            user=cls.user, name="My saved field", nuts2_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2010, 12, 31),
        )
        cls.earlier = AssessmentRun.objects.create(
            user=cls.user, name="My earlier run", nuts2_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2010, 12, 31), snapshot={},
        )

    def test_situations_page_lists_situations_only(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("situations"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My saved field")
        self.assertNotContains(response, "My earlier run")
        self.assertContains(response, reverse("history"))

    def test_history_page_lists_runs_only(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("history") + f"?run={self.earlier.id}")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My earlier run")
        self.assertNotContains(response, "My saved field")
        self.assertEqual(response.context["selected"], self.earlier)

    def test_run_lists_do_not_load_the_stored_points(self):
        # A long daily run stores megabytes of points; a list of them filled the server's memory.
        from lumenix.models import AssessmentRun

        run = self.earlier
        for _ in range(2):
            run = AssessmentRun.objects.create(
                user=self.user, name="Rerun", parent_run=run, start_date=run.start_date, end_date=run.end_date,
                snapshot={"series": [], "stats": {"days": 42}},
            )
        self.client.force_login(self.user)
        history = self.client.get(reverse("history") + f"?run={run.id}")
        overview = self.client.get(reverse("overview"))
        self.assertEqual(history.context["selected_stats"], {"days": 42})   # the selected run is loaded
        listed = [r for r in history.context["runs"] if r.pk != run.pk] + list(overview.context["recent_requests"])
        listed += [r.parent_run for r in history.context["runs"] if r.parent_run_id]
        listed += admin.site._registry[AssessmentRun].get_queryset(RequestFactory().get("/"))
        self.assertEqual(len(listed), 2 + 3 + 2 + 3)
        for item in listed:
            self.assertIn("snapshot", item.get_deferred_fields())
        self.assertEqual([r.version for r in history.context["runs"]], [3, 2, 1])

    def test_old_tab_links_redirect_with_their_query(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("situations") + f"?tab=history&run={self.earlier.id}&q=earlier")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("history") + f"?run={self.earlier.id}&q=earlier")

    def test_sidebar_history_entry_points_at_the_new_page(self):
        from lumenix.models import AdminMenuMaster

        self.assertEqual(AdminMenuMaster.objects.get(menu_name="History").menu_route, "history")
        self.assertFalse(AdminMenuMaster.objects.filter(menu_route="/situations/?tab=history").exists())

    def test_sidebar_growth_map_entry_fits_one_line(self):
        from lumenix.models import AdminMenuMaster

        row = AdminMenuMaster.objects.get(menu_route="pathogen-growth")
        self.assertEqual(row.menu_name, "Pathogen growth")
        self.assertEqual(row.note, "")

    def test_deleting_a_run_returns_to_the_history(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("assessment-delete", args=[self.earlier.id]))
        self.assertEqual(response["Location"], reverse("history"))


# ---------------------------------------------------------------------------
# Second audit, December 2026: cold floor, NaN temperatures, admin deletes,
# sync parking, legacy routes.
# ---------------------------------------------------------------------------

U_SHAPED = [[-20.0, 48.0], [-10.0, 50.0], [-2.0, 22.0], [0.0, 7.0], [3.0, 0.5], [5.0, 0.0], [6.0, 0.1],
            [10.0, 7.6], [15.0, 40.0], [20.0, 60.0], [25.0, 75.0], [30.0, 80.0]]
RISING = [[0.0, 0.0], [5.0, 0.0], [10.0, 7.0], [20.0, 60.0], [30.0, 80.0]]


class ColdFloorTests(SimpleTestCase):
    """The index is zero below the point where the sampled curve bottoms out on the cold side."""

    def test_u_shaped_curve_has_a_floor_at_its_cold_minimum(self):
        from lumenix.services.growth_potential import cold_floor
        self.assertEqual(cold_floor(U_SHAPED), 5.0)

    def test_rising_curve_has_no_floor(self):
        from lumenix.services.growth_potential import cold_floor
        # The warmest zero is at 5 °C, below which everything is already zero: same effect either way.
        self.assertEqual(cold_floor(RISING), 5.0)
        self.assertIsNone(cold_floor([[1.0, 0.0], [2.0, 1.0], [3.0, 2.0]]))
        self.assertIsNone(cold_floor([]))

    def test_grid_is_zero_below_the_floor(self):
        from lumenix.services.growth_potential import _densify
        grid = dict(_densify(U_SHAPED, 5.0))
        self.assertEqual(grid[-10.0], 0.0)
        self.assertEqual(grid[4.99], 0.0)
        self.assertGreater(grid[20.0], 50.0)


class BackfillFloorTests(TestCase):
    """Re-running the backfill sets stored values below the floor to 0."""

    def test_rows_below_the_floor_become_zero(self):
        from lumenix.models import GrowthPotentialLookup, PathogenConcentrationRecord, PathogenQuerySpec
        from lumenix.services.growth_potential import backfill, cold_floor

        GrowthPotentialLookup.objects.create(
            plant="lettuce", pathogen="listeria", y0=4.0, horizon_hours=72, t_eval_hours=48,
            samples=U_SHAPED, t_min=-20.0, t_max=30.0, t_floor=cold_floor(U_SHAPED), sample_count=len(U_SHAPED),
        )
        PathogenQuerySpec.objects.create(
            name="s", plant="lettuce", pathogen="listeria", nuts_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2000, 12, 31),
        )
        common = dict(plant="lettuce", pathogen="listeria", nuts_code="ZZ99")
        frozen = PathogenConcentrationRecord.objects.create(observed_on=date(2000, 1, 1), temperature_c=-10.0, growth_potential_auc=50.0, **common)
        cold = PathogenConcentrationRecord.objects.create(observed_on=date(2000, 1, 2), temperature_c=3.0, **common)
        warm = PathogenConcentrationRecord.objects.create(observed_on=date(2000, 7, 1), temperature_c=20.0, **common)
        nan = PathogenConcentrationRecord.objects.create(observed_on=date(2000, 8, 1), temperature_c=float("nan"), **common)

        totals = backfill("lettuce", "listeria")

        self.assertEqual(totals["floor"], 5.0)
        self.assertEqual(totals["updated"], 2)       # the two NULL rows filled from the grid (3 °C lands on 0 there)
        self.assertEqual(totals["refloored"], 1)     # the stored 50 at -10 °C
        self.assertEqual(totals["nan_cleared"], 1)
        self.assertEqual(totals["missing_temperature"], 1)
        for row in (frozen, cold, warm, nan):
            row.refresh_from_db()
        self.assertEqual(frozen.growth_potential_auc, 0.0)   # was 50 from the artefact
        self.assertEqual(cold.growth_potential_auc, 0.0)
        self.assertAlmostEqual(warm.growth_potential_auc, 60.0, places=2)
        self.assertIsNone(nan.temperature_c)
        self.assertIsNone(nan.growth_potential_auc)


class IngestFloorAndNaNTests(TestCase):
    """At ingest, NaN temperatures become NULL and days below the floor get a zero index."""

    def test_sync_applies_floor_and_drops_nan(self):
        from lumenix.models import PathogenConcentrationRecord, PathogenQuerySpec
        from lumenix.services import pathogen_query

        spec = PathogenQuerySpec.objects.create(
            name="s", plant="lettuce", pathogen="listeria", nuts_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2000, 1, 3),
        )
        curve = [[0, 4.0], [24, 5.0], [48, 6.0], [72, 6.5]]
        payload = {
            "request": {"plant": "lettuce", "pathogen": "listeria", "nutsCode": "ZZ99"},
            "provenance": {},
            "results": [
                {"time": "2000-01-01", "outcome": curve, "variable": float("nan")},
                {"time": "2000-01-02", "outcome": curve, "variable": -12.0},
                {"time": "2000-01-03", "outcome": curve, "variable": 18.0},
            ],
        }
        with _patch.object(pathogen_query, "fetch_pathogen_concentration", return_value=payload), \
                _patch.object(pathogen_query, "_t_eval_hours", return_value=48.0), \
                _patch.object(pathogen_query, "_t_floor", return_value=5.0), \
                _patch.object(pathogen_query.time, "sleep"):
            pathogen_query.sync_pathogen_query_spec(spec)

        rows = {r.observed_on.day: r for r in PathogenConcentrationRecord.objects.filter(nuts_code="ZZ99")}
        self.assertIsNone(rows[1].temperature_c)
        self.assertIsNone(rows[1].growth_potential_auc)
        self.assertEqual(rows[2].growth_potential_auc, 0.0)
        self.assertAlmostEqual(rows[3].growth_potential_auc, 24.0, places=2)  # left sum: (5-4)*24 within 48 h


class SpecFormRulesTests(TestCase):
    """Bulk generate refuses a typed region with the scope left at 'all'; both forms refuse dates outside the data."""

    @classmethod
    def setUpTestData(cls):
        from lumenix.models import Concept, NutsRegion, Vocabulary

        plants = Vocabulary.objects.create(id="plants")
        pathogens = Vocabulary.objects.create(id="pathogens")
        Concept.objects.create(vocabulary=plants, uri="https://example.org/vocab#concept/plant/lettuce", pref_label={"en": "Lettuce"}, ambrosia_supported=True)
        Concept.objects.create(vocabulary=pathogens, uri="https://example.org/vocab#concept/pathogen/salmonella", pref_label={"en": "Salmonella"}, ambrosia_supported=True)
        NutsRegion.objects.create(iri="http://data.europa.eu/nuts/code/ZZ99", notation="ZZ99", level=2, pref_label="Testland")

    def test_bulk_generate_scope_guard(self):
        from lumenix.admin import PathogenBulkGenerateForm

        data = {"plant": "lettuce", "pathogen": "salmonella", "nuts_scope": "all_nuts2", "nuts_code": "ZZ99",
                "start_date": "2000-01-01", "end_date": "2000-12-31"}
        form = PathogenBulkGenerateForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn("nuts_scope", form.errors)
        self.assertTrue(PathogenBulkGenerateForm({**data, "nuts_scope": "single_nuts2"}).is_valid())

    def test_single_spec_form_enforces_the_data_period(self):
        from lumenix.admin import PathogenQuerySpecAdminForm

        data = {"status": "1", "plant": "lettuce", "pathogen": "salmonella", "nuts_code": "ZZ99",
                "start_date": "1900-01-01", "end_date": "2000-12-31", "time_scale": "daily"}
        form = PathogenQuerySpecAdminForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn("start_date", form.errors)


@override_settings(CACHES=LOCMEM_CACHE)
class DeleteScopeTests(TestCase):
    """Dates delete only specs that lie inside them; big deletes go to the background."""

    def setUp(self):
        from django.core.cache import cache
        from lumenix.models import NutsRegion, PathogenConcentrationRecord, PathogenQuerySpec

        cache.clear()
        NutsRegion.objects.create(iri="http://data.europa.eu/nuts/code/ZZ99", notation="ZZ99", level=2, pref_label="Testland")
        self.long_spec = PathogenQuerySpec.objects.create(
            name="long", plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
            start_date=date(1971, 1, 1), end_date=date(2095, 12, 31), last_synced_at=timezone.now(),
        )
        self.year_spec = PathogenQuerySpec.objects.create(
            name="year", plant="lettuce", pathogen="salmonella", nuts_code="ZZ98",
            start_date=date(2003, 1, 1), end_date=date(2003, 12, 31), last_synced_at=timezone.now(),
        )
        for day in (date(2002, 6, 1), date(2003, 6, 1), date(2004, 6, 1)):
            PathogenConcentrationRecord.objects.create(plant="lettuce", pathogen="salmonella", nuts_code="ZZ99", observed_on=day)

    def test_a_year_range_keeps_the_overlapping_long_spec(self):
        from lumenix.models import PathogenConcentrationRecord, PathogenQuerySpec
        from lumenix.services.pathogen_delete import delete_scope, filter_specs

        scope = {"plant": "", "pathogen": "", "nuts_code": "", "start_date": "2003-01-01", "end_date": "2003-12-31"}
        self.assertEqual(set(filter_specs(**scope, within=False)), {self.long_spec, self.year_spec})
        self.assertEqual(set(filter_specs(**scope, within=True)), {self.year_spec})

        totals = delete_scope(scope, "both")
        self.assertEqual((totals["records"], totals["specs"]), (1, 1))
        self.assertTrue(PathogenQuerySpec.objects.filter(pk=self.long_spec.pk).exists())
        self.assertFalse(PathogenQuerySpec.objects.filter(pk=self.year_spec.pk).exists())
        self.assertEqual(PathogenConcentrationRecord.objects.count(), 2)
        self.long_spec.refresh_from_db()
        self.assertIsNone(self.long_spec.last_synced_at)  # its 2003 rows went: refetch

    @override_settings(CELERY_BROKER_URL="redis://example/0")
    def test_bulk_page_hands_a_big_delete_to_the_background(self):
        self.client.force_login(_staff_user("deleter", "delete_pathogenconcentrationrecord", "delete_pathogenqueryspec"))
        data = {"plant": "", "pathogen": "", "nuts_code": "ZZ99", "start_date": "", "end_date": "",
                "delete_target": "records", "confirm_delete": "on", "confirmed": "1"}
        with _patch("lumenix.admin._record_count_preview", return_value=(300_000, True)), \
                _patch("lumenix.admin.delete_pathogen_scope_task") as task:
            response = self.client.post(reverse("admin:pathogen-bulk-delete"), data)
        self.assertEqual(response.status_code, 302)
        task.delay.assert_called_once()
        scope, target = task.delay.call_args.args
        self.assertEqual((scope["nuts_code"], target), ("ZZ99", "records"))
        from lumenix.models import PathogenConcentrationRecord
        self.assertEqual(PathogenConcentrationRecord.objects.count(), 3)  # nothing deleted inline

    @override_settings(CELERY_BROKER_URL="redis://example/0")
    def test_spec_action_hands_a_big_delete_to_the_background(self):
        from lumenix.models import PathogenQuerySpec

        self.client.force_login(_staff_user("spec-deleter", "view_pathogenqueryspec", "delete_pathogenqueryspec"))
        data = {"action": "delete_selected_specs_and_records", "_selected_action": [str(self.long_spec.pk)],
                "confirm_delete": "1", "index": "0"}
        with _patch("lumenix.admin.spec_record_count", return_value=(300_000, True)), \
                _patch("lumenix.admin.delete_specs_with_records_task") as task:
            response = self.client.post(reverse("admin:lumenix_pathogenqueryspec_changelist"), data)
        self.assertEqual(response.status_code, 302)
        task.delay.assert_called_once_with([self.long_spec.pk])
        self.assertTrue(PathogenQuerySpec.objects.filter(pk=self.long_spec.pk).exists())


class AmbraFailureNotStoredTests(TestCase):
    """An outage notice is streamed to the user but not kept as an answer."""

    def test_failure_text_is_not_saved(self):
        from django.http import StreamingHttpResponse
        from lumenix.models import AmbraMessage, AssessmentRun, UserProfile
        from lumenix.views.chart_ai import UPSTREAM_DOWN

        user = get_user_model().objects.create_user("asker", password="x", first_name="A", last_name="S")
        UserProfile.objects.update_or_create(user=user, defaults={"role": "farmer"})
        run = AssessmentRun.objects.create(user=user, name="t", start_date=date(2000, 1, 1), end_date=date(2010, 12, 31), snapshot={})
        self.client.force_login(user)
        fake = StreamingHttpResponse(iter([UPSTREAM_DOWN]), content_type="text/plain")
        with _patch("lumenix.views.ambra.chart_qa_stream", return_value=fake):
            response = self.client.post(
                reverse("assessment-ambra-ask", args=[run.id]), data='{"question": "why?"}', content_type="application/json",
            )
            body = b"".join(response.streaming_content).decode()
        self.assertEqual(body, UPSTREAM_DOWN)
        roles = list(AmbraMessage.objects.filter(run=run).values_list("role", flat=True))
        self.assertEqual(roles, [AmbraMessage.Role.USER])


class ZeroMeanVariabilityTests(TestCase):
    def test_outcome_page_does_not_print_none_percent(self):
        from lumenix.models import AssessmentRun, UserProfile

        user = get_user_model().objects.create_user("flat", password="x", first_name="F", last_name="L")
        UserProfile.objects.update_or_create(user=user, defaults={"role": "farmer"})
        run = AssessmentRun.objects.create(
            user=user, name="winter", nuts2_code="ZZ99", start_date=date(2000, 12, 1), end_date=date(2001, 2, 28),
            snapshot={"schema": 2, "series": [], "stats": {"days": 90, "mean": 0.0},
                      "variability": {"stddev": 0.0, "cv_pct": None, "min": 0.0, "max": 0.0, "years": 2}},
        )
        self.client.force_login(user)
        response = self.client.get(reverse("assessment-outcome", args=[run.id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "None%")
        self.assertContains(response, "did not move in this period")


@override_settings(CACHES=LOCMEM_CACHE)
class AutoSyncParkingTests(TestCase):
    """The scheduled sync parks a spec that cannot be synced, and skips stored chunks."""

    def setUp(self):
        from django.core.cache import cache
        from lumenix.models import PathogenQuerySpec

        cache.clear()
        self.spec = PathogenQuerySpec.objects.create(
            name="s", plant="lettuce", pathogen="salmonella", nuts_code="ZZ99",
            start_date=date(2000, 1, 1), end_date=date(2000, 1, 7),
        )

    def test_missing_model_deactivates_the_spec(self):
        from lumenix.tasks import auto_sync_pending_pathogen_specs_task

        with _patch("lumenix.tasks.sync_pathogen_query_spec", return_value={"model_missing": True, "successful_chunks": 0}):
            result = auto_sync_pending_pathogen_specs_task()
        self.spec.refresh_from_db()
        self.assertEqual(self.spec.status, 0)
        self.assertEqual(result["deactivated"], 1)

    def _second_spec(self):
        from lumenix.models import PathogenQuerySpec

        return PathogenQuerySpec.objects.create(
            name="s2", plant="lettuce", pathogen="salmonella", nuts_code="ZZ98",
            start_date=date(2000, 1, 1), end_date=date(2000, 1, 7),
        )

    def test_an_outage_parks_nothing_and_tries_one_spec_per_run(self):
        from lumenix.models import PathogenQuerySpec
        from lumenix.tasks import auto_sync_pending_pathogen_specs_task

        second = self._second_spec()
        empty = {"model_missing": False, "successful_chunks": 0, "failed_ranges": [{}]}
        with _patch("lumenix.tasks.sync_pathogen_query_spec", return_value=empty) as sync:
            for _ in range(8):
                result = auto_sync_pending_pathogen_specs_task()
        self.assertEqual([call.args[0].pk for call in sync.call_args_list], [self.spec.pk, second.pk] * 4)
        self.assertEqual(result["remaining"], 2)
        self.assertEqual(PathogenQuerySpec.active_objects.count(), 2)

    def test_one_broken_spec_does_not_block_the_queue(self):
        from lumenix.models import PathogenQuerySpec
        from lumenix.tasks import auto_sync_pending_pathogen_specs_task

        second = self._second_spec()
        calls = []

        def sync(spec):
            calls.append(spec.pk)
            if spec.pk == self.spec.pk:
                raise KeyError("odd reply")
            PathogenQuerySpec.objects.filter(pk=spec.pk).update(last_synced_at=timezone.now())
            return {"successful_chunks": 1}

        with _patch("lumenix.tasks.sync_pathogen_query_spec", side_effect=sync), self.assertLogs("lumenix.tasks", "ERROR"):
            result = auto_sync_pending_pathogen_specs_task()
        self.assertEqual(calls, [self.spec.pk, second.pk])
        self.assertEqual(result["remaining"], 1)
        self.spec.refresh_from_db()
        self.assertEqual(self.spec.status, 1)

    def test_a_chunk_already_stored_is_not_fetched_again(self):
        from lumenix.models import PathogenConcentrationRecord
        from lumenix.services import pathogen_query

        for day in range(1, 8):
            PathogenConcentrationRecord.objects.create(plant="lettuce", pathogen="salmonella", nuts_code="ZZ99", observed_on=date(2000, 1, day))
        with _patch.object(pathogen_query, "fetch_pathogen_concentration") as fetch, \
                _patch.object(pathogen_query, "DEFAULT_CHUNK_DAYS", 7), _patch.object(pathogen_query, "REFETCH_COMPLETE_CHUNKS", False):
            result = pathogen_query.sync_pathogen_query_spec(self.spec)
        fetch.assert_not_called()
        self.assertEqual((result["skipped_chunks"], result["successful_chunks"]), (1, 1))
        self.spec.refresh_from_db()
        self.assertIsNotNone(self.spec.last_synced_at)


class EmptySyncReplyTests(TestCase):
    """A successful but empty SCiO reply must not mark everything as deleted."""

    def test_regions_survive(self):
        from lumenix.models import NutsRegion
        from lumenix.services import nuts_sync

        NutsRegion.objects.create(iri="http://x/ZZ99", notation="ZZ99", level=2, pref_label="Z")
        with _patch.object(nuts_sync, "fetch_nuts", return_value={"levels": []}), self.assertRaises(ValueError):
            nuts_sync.sync_nuts(2)
        self.assertEqual(NutsRegion.objects.get(notation="ZZ99").status, 1)

    def test_crops_survive(self):
        from lumenix.models import Concept, Vocabulary
        from lumenix.services import vocabulary_sync

        vocab, _ = Vocabulary.objects.get_or_create(id="plants")
        Concept.objects.create(vocabulary=vocab, uri="http://x/lettuce", pref_label={"en": "Lettuce"}, content_hash="x")
        for reply in ({}, {"schemes": [{"id": "http://x/scheme", "concepts": []}]}):
            with _patch.object(vocabulary_sync, "fetch_vocabulary", return_value=reply), self.assertRaises(ValueError):
                vocabulary_sync.sync_vocabulary("plants")
        self.assertEqual(Concept.objects.get(uri="http://x/lettuce").status, 1)

    def test_models_survive(self):
        from lumenix.models import ScioModel
        from lumenix.services import models_sync

        ScioModel.objects.create(external_id="m1", name="Model")
        with _patch.object(models_sync, "fetch_models", return_value={"models": []}), self.assertRaises(ValueError):
            models_sync.sync_models()
        self.assertEqual(ScioModel.objects.get(external_id="m1").status, 1)


class LegacyRoutesGoneTests(SimpleTestCase):
    def test_toxin_and_pathogen_routes_are_removed(self):
        from django.urls import NoReverseMatch
        for name in ("risk-charts-toxin", "risk-charts-pathogen"):
            with self.assertRaises(NoReverseMatch):
                reverse(name)


class TemperatureSeamTests(SimpleTestCase):
    """Comparisons stay on one side of the 2006 seam in the temperature data when the run allows."""

    def windows(self, lo, hi):
        from lumenix.views.assessment import AssessmentGrowthComparisonView
        return AssessmentGrowthComparisonView()._default_windows(lo, hi)

    def test_crossing_detection(self):
        from lumenix.services.assessment import crosses_seam
        self.assertTrue(crosses_seam((1991, 2005), (2006, 2020)))   # one window each side
        self.assertTrue(crosses_seam((1991, 2020)))                 # one window spanning it
        self.assertFalse(crosses_seam((2006, 2012), (2013, 2020)))
        self.assertFalse(crosses_seam((1971, 1990), (1991, 2005)))

    def test_long_run_uses_normals_after_the_seam(self):
        self.assertEqual(self.windows(1971, 2095), (2006, 2035, 2066, 2095))
        self.assertEqual(self.windows(2006, 2095), (2006, 2035, 2066, 2095))

    def test_run_across_the_seam_splits_its_years_from_2006(self):
        # 1991-2020 held 15 years each side; both windows now come from 2006 on.
        self.assertEqual(self.windows(1991, 2020), (2006, 2012, 2013, 2020))

    def test_too_few_years_after_the_seam_falls_back_to_the_whole_span(self):
        from lumenix.services.assessment import crosses_seam
        windows = self.windows(2000, 2012)   # only 7 years from 2006: not two windows of 5
        self.assertEqual(windows, (2000, 2005, 2006, 2012))
        self.assertTrue(crosses_seam(windows[:2], windows[2:]))

    def test_runs_wholly_on_one_side_split_in_half(self):
        self.assertEqual(self.windows(1971, 2000), (1971, 1985, 1986, 2000))
        self.assertEqual(self.windows(2010, 2095), (2010, 2052, 2053, 2095))

    def test_short_run_is_refused(self):
        with self.assertRaises(ValueError):
            self.windows(2016, 2024)


class MarkEmailsVerifiedTests(TestCase):
    def test_dry_run_changes_nothing_and_the_real_run_verifies(self):
        from io import StringIO

        from allauth.account.models import EmailAddress
        from django.core.management import call_command

        user = get_user_model().objects.create_user("mail", email="mail@example.org", password="x")
        out = StringIO()
        call_command("mark_existing_emails_verified", "--dry-run", stdout=out)
        self.assertIn("would verify: mail@example.org", out.getvalue())
        self.assertFalse(EmailAddress.objects.exists())

        call_command("mark_existing_emails_verified", stdout=out)
        address = EmailAddress.objects.get(user=user)
        self.assertTrue(address.verified and address.primary)

        out = StringIO()
        call_command("mark_existing_emails_verified", stdout=out)
        self.assertIn("0 address(es) updated", out.getvalue())


class DarkModeTests(TestCase):
    """The light/dark switch is on every page, and the texts about shades follow it."""

    def test_switch_is_on_the_login_page_and_in_the_top_bar(self):
        from lumenix.models import UserProfile

        user = get_user_model().objects.create_user("dark", password="x", first_name="D", last_name="M")
        UserProfile.objects.update_or_create(user=user, defaults={"role": "farmer"})
        login = self.client.get(reverse("account_login")).content.decode()
        self.client.force_login(user)
        overview = self.client.get(reverse("overview")).content.decode()
        for page in (login, overview):
            self.assertEqual(page.count("data-theme-toggle"), 1)
            # Before the stylesheets, or a dark page flashes white while it loads.
            self.assertLess(page.index("js/theme.js"), page.index('rel="stylesheet"'))
            self.assertIn("css/theme.css", page)

    def test_every_page_with_charts_loads_the_dark_chart_colours(self):
        from django.conf import settings

        templates = settings.BASE_DIR / "templates"
        pages = [p for p in templates.rglob("*.html") if "echarts.min.js" in p.read_text()]
        self.assertTrue(pages)
        for page in pages:
            text = page.read_text()
            self.assertIn("js/chart_theme.js", text, page)
            self.assertLess(text.index("echarts.min.js"), text.index("js/chart_theme.js"), page)

    def test_advice_about_shades_is_reversed_with_the_colour_scale(self):
        # "Dark months are the risky months" would tell a dark-mode reader the opposite.
        import re

        from django.utils.html import conditional_escape

        from lumenix.templatetags.theme_words import shade_words
        from lumenix.views.assessment import ROLE_HINTS

        def shown(html, hidden):
            return re.sub(r"<[^>]+>", "", re.sub(rf'<span class="{hidden}">.*?</span>', "", html))

        for hint in [*ROLE_HINTS["seasonal"].values(), *ROLE_HINTS["geo"].values()]:
            html = shade_words(hint)
            self.assertEqual(shown(html, "if-dark"), str(conditional_escape(hint)))
            # Only "darker", standing in for "lighter", may be left.
            self.assertNotRegex(shown(html, "if-light"), r"(?i)\b(dark|darkens|lighter)\b")
        self.assertEqual(shown(shade_words("Darker is more, lighter is less."), "if-light"), "Brighter is more, darker is less.")
        self.assertIn("&lt;b&gt;", shade_words("<b>dark</b>"))
