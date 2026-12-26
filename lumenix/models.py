# lumenix/models.py

import hashlib
import json

from django.conf import settings
from django.contrib.gis.db import models as gis_models
from django.contrib.gis.db.models import Index as GISIndex
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator, MinValueValidator, MaxValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils import timezone


class ActivePageManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(status=1)


class BaseModel(models.Model):
    STATUS_CHOICES = [
        (1, 'Active'),
        (0, 'Inactive'),
        (2, 'Deleted'),
    ]

    status = models.SmallIntegerField(choices=STATUS_CHOICES, default=1, verbose_name='Status')
    deleted_at = models.DateTimeField(null=True, blank=True, verbose_name='Deleted At')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Created At')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Updated At')

    objects = models.Manager()  # Default manager.
    active_objects = ActivePageManager()  # Custom manager for active objects.

    class Meta:
        abstract = True

    def soft_delete(self):
        self.status = 2
        self.deleted_at = timezone.now()
        self.save()


class Vocabulary(models.Model):
    """
    A top-level vocabulary: e.g. 'plants' or 'pathogens'.
    Keeping it generic so the same tables serve both vocabs.
    """
    VOCAB_IDS = (
        ("plants", "Plants"),
        ("pathogens", "Pathogens"),
    )
    id = models.CharField(primary_key=True, max_length=32, choices=VOCAB_IDS)  # 'plants' / 'pathogens'
    status = models.SmallIntegerField(default=1, choices=((1, "Active"), (0, "Inactive"), (2, "Deleted")), db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "vocabulary"
        verbose_name = "Vocabulary"
        verbose_name_plural = "Vocabularies"

    def __str__(self):
        return self.id


class Scheme(models.Model):
    """
    A SKOS ConceptScheme entry as returned by the API.
    """
    vocabulary = models.ForeignKey(Vocabulary, on_delete=models.CASCADE, related_name="schemes")
    uri = models.URLField(unique=True, help_text="ConceptScheme @id, e.g. https://.../vocab/scheme/cereal")
    title = models.JSONField(default=dict, blank=True)        # { "en": "Cereal Vocabulary", ... }
    description = models.JSONField(default=dict, blank=True)  # { "en": "..." }
    status = models.SmallIntegerField(default=1, choices=((1, "Active"), (0, "Inactive"), (2, "Deleted")), db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "vocabulary_scheme"
        indexes = [models.Index(fields=["vocabulary"])]
        verbose_name = "Schema"
        verbose_name_plural = "Schemas"

    def __str__(self):
        return self.title.get("en") or self.uri


class Concept(models.Model):
    """
    A SKOS Concept. We key by 'uri' which is globally unique.
    """
    vocabulary = models.ForeignKey(Vocabulary, on_delete=models.CASCADE, related_name="concepts")
    scheme = models.ForeignKey(Scheme, on_delete=models.SET_NULL, null=True, blank=True, related_name="concepts")

    uri = models.URLField(unique=True, help_text="Concept @id, e.g. https://.../vocab/concept/cereal/barley")

    # Labels & definitions are multilingual JSON blobs as in the API
    pref_label = models.JSONField(default=dict, blank=True)
    alt_label = models.JSONField(default=dict, blank=True)
    definition = models.JSONField(default=dict, blank=True)
    notation   = models.JSONField(default=dict, blank=True)

    ambrosia_supported = models.BooleanField(default=False)
    status = models.SmallIntegerField(default=1, choices=((1, "Active"), (0, "Inactive"), (2, "Deleted")), db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    # Relationship lists are URIs: keep as JSON array(s) to avoid cross-row integrity headaches
    broader     = models.JSONField(default=list, blank=True)
    narrower    = models.JSONField(default=list, blank=True)
    exact_match = models.JSONField(default=list, blank=True)
    close_match = models.JSONField(default=list, blank=True)
    related     = models.JSONField(default=list, blank=True)
    in_scheme   = models.JSONField(default=list, blank=True)

    # Normalised fingerprint of the fields; lets us detect substantive change efficiently
    content_hash = models.CharField(max_length=64, db_index=True)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "vocabulary_concept"
        indexes = [
            models.Index(fields=["vocabulary"]),
            models.Index(fields=["scheme"]),
            models.Index(fields=["content_hash"]),
        ]
        verbose_name = "Concept"
        verbose_name_plural = "Concepts"

    def __str__(self):
        return self.pref_label.get("en") or self.uri


class PlantConceptManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(vocabulary_id="plants", status=1)


class PathogenConceptManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(vocabulary_id="pathogens", status=1)


class PlantConcept(Concept):
    objects = PlantConceptManager()
    class Meta:
        proxy = True
        verbose_name = "Plant Concept"
        verbose_name_plural = "Plant Concepts"


class PathogenConcept(Concept):
    objects = PathogenConceptManager()
    class Meta:
        proxy = True
        verbose_name = "Pathogen Concept"
        verbose_name_plural = "Pathogen Concepts"


class ConceptHistory(models.Model):
    """
    Append-only snapshot of a Concept whenever it changes.
    Stores the full JSON payload (+ hash) so we can diff later.
    """
    concept = models.ForeignKey(Concept, on_delete=models.CASCADE, related_name="history")
    change_type = models.CharField(max_length=16, choices=(("created","created"),("updated","updated")))
    changed_at = models.DateTimeField(default=timezone.now, db_index=True)
    content_hash = models.CharField(max_length=64)
    snapshot = models.JSONField()  # full concept dict as we persisted it

    class Meta:
        db_table = "vocabulary_concept_history"
        indexes = [models.Index(fields=["concept", "changed_at"])]
        verbose_name = "Concept History"
        verbose_name_plural = "Concept History"


class NutsRegion(models.Model):
    """
    NUTS region entry fetched from /api/nuts/{level}.
    """
    iri = models.URLField(unique=True, help_text="NUTS IRI, e.g. http://data.europa.eu/nuts/code/NL42")
    notation = models.CharField(max_length=16, db_index=True, help_text="NUTS code, e.g. NL42")
    level = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(3)],
        db_index=True,
        help_text="NUTS level: 0, 1, 2, 3",
    )
    pref_label = models.CharField(max_length=255, db_index=True, help_text="Primary label from API")
    alt_labels_en = models.JSONField(default=list, blank=True, help_text="English alternative labels")
    status = models.SmallIntegerField(default=1, choices=((1, "Active"), (0, "Inactive"), (2, "Deleted")), db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nuts_regions"
        indexes = [
            models.Index(fields=["level", "notation"]),
            models.Index(fields=["level", "pref_label"]),
        ]
        unique_together = [("level", "notation")]
        verbose_name = "NUTS Region"
        verbose_name_plural = "NUTS Regions"

    def __str__(self):
        return f"L{self.level} {self.notation} - {self.pref_label}"


class ScioModel(models.Model):
    """
    Model registry entry fetched from /api/models.
    """
    external_id = models.CharField(max_length=64, unique=True, db_index=True, help_text="Model id from API payload")
    name = models.CharField(max_length=1024, db_index=True)
    source_url = models.TextField(help_text="Model download/source URL")
    image_tag = models.CharField(max_length=512, blank=True, default="")
    cpu_cores_required = models.FloatField(default=0.0)
    ram_gb_required = models.FloatField(default=0.0)
    gpu_count_required = models.PositiveIntegerField(default=0)
    gpu_memory_gb_required = models.FloatField(default=0.0)
    min_cuda_version_required = models.CharField(max_length=64, null=True, blank=True)
    source_timestamp = models.BigIntegerField(null=True, blank=True, help_text="models[n]._id.timestamp")
    source_date_ms = models.BigIntegerField(null=True, blank=True, help_text="models[n]._id.date")
    status = models.SmallIntegerField(default=1, choices=((1, "Active"), (0, "Inactive"), (2, "Deleted")), db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "scio_models"
        indexes = [
            models.Index(fields=["name"]),
            models.Index(fields=["updated_at"]),
        ]
        verbose_name = "Model"
        verbose_name_plural = "Models"

    def __str__(self):
        return f"{self.name} ({self.external_id})"


class ClimateData(BaseModel):
    timestamp = models.DateTimeField(verbose_name="Timestamp")
    location = gis_models.PointField(geography=True, null=True, blank=True)
    temperature_2m = models.FloatField(verbose_name="2m Temperature (°C)", default=0.0)
    sea_surface_temperature = models.FloatField(
        verbose_name="Sea Surface Temperature (°C)",
        default=0.0, null=True, blank=True
    )
    max_temperature_2m = models.FloatField(
        verbose_name="Max 2m Temperature (°C)",
        default=0.0, null=True, blank=True
    )
    min_temperature_2m = models.FloatField(
        verbose_name="Min 2m Temperature (°C)",
        default=0.0, null=True, blank=True
    )
    skin_temperature = models.FloatField(
        verbose_name="Skin Temperature (°C)",
        default=0.0, null=True, blank=True
    )

    class Meta:
        db_table = "climate_data"
        verbose_name = "Climate Data"
        verbose_name_plural = "Climate Data Records"
        indexes = [
            models.Index(fields=["timestamp"]),
            GISIndex(fields=["location"]),
            # models.Index(fields=["latitude", "longitude"]),
        ]

    def clean(self):
        """Ensure temperature values are within a reasonable range."""
        for field in ["temperature_2m", "sea_surface_temperature", "max_temperature_2m", "min_temperature_2m",
                      "skin_temperature"]:
            value = getattr(self, field, None)
            if value is not None and not (-100 <= value <= 100):
                raise ValidationError({field: f"{field} must be within the range of -100 to 100°C."})

    def __str__(self):
        if self.location:
            return f"{self.timestamp} - {self.temperature_2m}°C at ({self.location.y}, {self.location.x})"
        return f"{self.timestamp} - {self.temperature_2m}°C (No location)"


class TimeScale(models.TextChoices):
    WEEKLY = "weekly", _("Weekly")
    MONTHLY = "monthly", _("Monthly")
    QUARTERLY = "quarterly", _("Quarterly")
    YEARLY = "yearly", _("Yearly")
    DECADE = "decade", _("Decade")

class ClimateModelChoices(models.TextChoices):
    RCP26 = "RCP2.6", "RCP2.6"
    RCP45 = "RCP4.5", "RCP4.5"
    RCP6  = "RCP6",   "RCP6"
    RCP85 = "RCP8.5", "RCP8.5"

class SimulationKey(BaseModel):
    """
    Defines a unique simulation REQUEST (used for caching).
    Multiple runs (job_ids) can reference the same key.
    """
    simulation_type = models.CharField(max_length=64)  # e.g. "disease-risk"
    crop = models.CharField(max_length=255)
    nuts_id = models.CharField(
        max_length=8,
        validators=[RegexValidator(r"^[A-Z]{2}\d{1,2}$", message="NUTS code like NL4 or NL42")],
    )
    climate_model = models.CharField(max_length=16, choices=ClimateModelChoices.choices)
    time_period_start = models.DateField()
    time_period_end = models.DateField()
    time_scale = models.CharField(max_length=16, choices=TimeScale.choices)

    # Stable hash over the above fields – unique cache key.
    request_hash = models.CharField(max_length=64, unique=True, editable=False)

    class Meta:
        db_table = "simulation_keys"
        indexes = [
            models.Index(fields=[
                "simulation_type", "crop", "nuts_id", "climate_model",
                "time_scale", "time_period_start", "time_period_end"
            ], name="idx_simkey_fields"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["simulation_type", "crop", "nuts_id", "climate_model",
                        "time_scale", "time_period_start", "time_period_end"],
                name="uq_simkey_fields"
            ),
        ]

    def clean(self):
        # Ensure start <= end
        if self.time_period_start and self.time_period_end:
            if self.time_period_start > self.time_period_end:
                raise ValidationError({"time_period_start": "Start date must be before end date."})

    def save(self, *args, **kwargs):
        # Compute stable request_hash before save
        key_fields = {
            "simulation_type": self.simulation_type,
            "crop": self.crop,
            "nuts_id": self.nuts_id,
            "climate_model": self.climate_model,
            "time_scale": self.time_scale,
            "time_period_start": self.time_period_start.isoformat() if self.time_period_start else "",
            "time_period_end": self.time_period_end.isoformat() if self.time_period_end else "",
        }
        s = json.dumps(key_fields, sort_keys=True, separators=(",", ":"))
        self.request_hash = hashlib.sha256(s.encode()).hexdigest()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.simulation_type}:{self.crop}:{self.nuts_id} [{self.time_period_start}→{self.time_period_end}]"


class SimulationRun(BaseModel):
    STATUS_CHOICES = [
        ("submitted", "Submitted"),
        ("queued", "Queued"),
        ("in_progress", "In Progress"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    job_id = models.CharField(max_length=128, primary_key=True)
    sim_key = models.ForeignKey(SimulationKey, on_delete=models.CASCADE, related_name="runs")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES)

    submission_timestamp = models.BigIntegerField(null=True, blank=True)
    completion_timestamp = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "simulation_runs"
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["sim_key", "updated_at"]),
        ]

    def __str__(self):
        return f"{self.job_id} ({self.status})"


class SimulationResult(models.Model):
    """
    Result series for a run. Current API returns two numeric columns per row.
    """
    job = models.ForeignKey(SimulationRun, on_delete=models.CASCADE, related_name="results")
    idx = models.PositiveIntegerField()  # 0..N order
    x = models.FloatField(null=True, blank=True)  # e.g., time index
    y = models.FloatField(null=True, blank=True)  # e.g., risk score

    class Meta:
        db_table = "simulation_results"
        constraints = [
            models.UniqueConstraint(fields=["job", "idx"], name="uq_result_job_idx"),
        ]
        indexes = [
            models.Index(fields=["job", "idx"]),
        ]

    def __str__(self):
        return f"{self.job.job_id}#{self.idx}: ({self.x}, {self.y})"


# class RoleMaster(models.Model):
#     """
#     User role (Farmer, Policy advisor, Distributor, ...)
#     """
#     name = models.CharField(max_length=100, unique=True)
#
#     class Meta:
#         db_table = "user_roles"
#         verbose_name = "Role Master"
#         verbose_name_plural = "Roles Master"
#
#     def __str__(self):
#         return self.name
#
#
# class UserProfile(models.Model):
#     """
#     One-to-one extension of the Django user storing the selected role.
#     """
#     user = models.OneToOneField(
#         settings.AUTH_USER_MODEL,
#         on_delete=models.CASCADE,
#         related_name="profile",
#     )
#     role = models.ForeignKey(RoleMaster, on_delete=models.PROTECT, related_name="users")
#
#     class Meta:
#         db_table = "user_profiles"
#
#     def __str__(self):
#         return f"{self.user} ({self.role})"

class DashboardViewMode(BaseModel):
    """
    A named dashboard mode, e.g. 'Default', 'Farmer View', 'Distributor View'.
    Not tied to users; the single user can switch between them.
    """
    code = models.SlugField(max_length=50, unique=True,
                            help_text="Stable identifier, e.g. 'default', 'farmer', 'distributor', 'admin'.",)
    label = models.CharField(max_length=100, help_text="Human-readable label, e.g. 'Farmer View'.",)
    description = models.TextField(blank=True, help_text="Optional description for this view/mode.",)
    is_default = models.BooleanField(default=False,
                                     help_text="If true, this is the fallback mode when none is explicitly chosen.",)

    class Meta:
        db_table = "dashboard_view_modes"

    def __str__(self):
        return self.label

    def clean(self):
        # Only one default mode allowed
        if self.is_default:
            qs = DashboardViewMode.objects.filter(is_default=True).exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError({"is_default": "Only one dashboard view mode can be default."})

    def save(self, *args, **kwargs):
        self.full_clean()  # ensures clean() runs
        super().save(*args, **kwargs)


class UserRole(models.TextChoices):
    """Self-declared role chosen on the V2 preferences screen (design 01-profile)."""
    FARMER = "farmer", "Farmer"
    FORESTER = "forester", "Forester"
    ADVISOR = "advisor", "Advisor"
    PRODUCER = "producer", "Producer"
    DISTRIBUTOR = "distributor", "Distributor"
    POLICY_MAKER = "policy_maker", "Policy maker"
    TECHNICIAN = "technician", "Technician"
    OTHER = "other", "Other"


class UserProfile(models.Model):
    """
    Per-user account metadata. For the dashboard use case this is where we assign
    the user's fixed dashboard mode instead of trusting a self-selected view.

    V2 adds the self-declared role and the technical-details preference. The
    role is a presentation preference only: it grants no permissions and does
    not imply model coverage. Until it is set, users are sent to the
    preferences page after login (see EnforceProfileCompletionMiddleware).
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    dashboard_mode = models.ForeignKey(
        DashboardViewMode,
        on_delete=models.PROTECT,
        related_name="assigned_users",
        null=True,
        blank=True,
        help_text="Assigned dashboard view for this user. When set, it overrides the cookie-based selector.",
    )
    role = models.CharField(
        max_length=32,
        choices=UserRole.choices,
        blank=True,
        default="",
        help_text="Self-declared role chosen on the preferences page. Empty until the user picks one.",
    )
    role_other = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Free-text role description, used when role is 'Other'.",
    )
    show_technical_details = models.BooleanField(
        default=False,
        help_text="Show model inputs and technical terms where available.",
    )
    preferences_saved_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the user last saved the preferences page.",
    )
    cohort = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Evaluation group this account belongs to, e.g. 'dr-greece-2026-11'. "
                  "Copied onto each UserEvent so workshop results can be split per Demonstrator Region.",
    )

    class Meta:
        db_table = "user_profiles"

    @property
    def role_label(self):
        if not self.role:
            return ""
        if self.role == UserRole.OTHER and self.role_other:
            return self.role_other
        return UserRole(self.role).label

    def __str__(self):
        if self.dashboard_mode_id:
            return f"{self.user} ({self.dashboard_mode})"
        return str(self.user)


# Which dashboard view mode (DashboardViewMode.code) each self-declared role
# uses. Farmer and Forester share the Producer layout (implementation handoff);
# roles without a dedicated mode fall back to the default view.
ROLE_TO_VIEW_MODE = {
    UserRole.FARMER: "producer",
    UserRole.FORESTER: "producer",
    UserRole.ADVISOR: "advisor",
    UserRole.PRODUCER: "producer",
    UserRole.DISTRIBUTOR: "distributor",
    UserRole.POLICY_MAKER: "policy-actor",
    UserRole.TECHNICIAN: "technician",
    UserRole.OTHER: "default",
}

class DashboardChart(BaseModel):
    """
    One chart/widget that can be placed onto the dashboard in one or more modes.
    """
    PAGE_CHOICES = [
        ("landing", "Dashboard landing page"),
        ("risk", "Risk charts page"),
    ]

    identifier = models.SlugField(max_length=100, unique=True,
                                  help_text="Stable key, e.g. 'climate_map', 'disease_risk_timeseries'.",)
    label = models.CharField(max_length=200, help_text="Name shown in admin, e.g. 'Climate Map (Europe)'.",)
    template_name = models.CharField(max_length=255,
                                     help_text="Django template to include for this chart, e.g. 'lumenix/charts/climate_map.html'.",)
    page_code = models.CharField(max_length=20, choices=PAGE_CHOICES, default="landing",
                                 help_text="Which high-level page this chart belongs to.",)

    # Open-ended “how”: layout, default filters, chart options, etc.
    default_config = models.JSONField(default=dict, blank=True,
                                      help_text="Optional default config (layout, filters, options...) for this chart.",)

    class Meta:
        db_table = "dashboard_charts"

    def __str__(self):
        return self.label


class DashboardViewChart(BaseModel):
    """
    Through model: which charts appear in which mode, with ordering and per-mode config overrides.
    """

    class Emphasis(models.TextChoices):
        PRIMARY = "primary", "Primary (prominent)"
        SECONDARY = "secondary", "Secondary (available, de-emphasised)"
        DISABLED = "disabled", "Disabled (visible but greyed out)"

    mode = models.ForeignKey(DashboardViewMode, on_delete=models.CASCADE, related_name="view_charts",)
    chart = models.ForeignKey(DashboardChart, on_delete=models.CASCADE, related_name="view_modes",)
    order = models.PositiveIntegerField(default=0, help_text="Ordering of charts within a mode.",)

    emphasis = models.CharField(
        max_length=12, choices=Emphasis.choices, default=Emphasis.PRIMARY,
        help_text="How prominent this chart is in this view. 'Disabled' greys it out instead of hiding it.",
    )

    config_override = models.JSONField(default=dict, blank=True,
                                       help_text="Optional per-mode override of chart config (the 'how').",)

    class Meta:
        db_table = "dashboard_view_charts"
        ordering = ["order"]
        unique_together = [("mode", "chart")]

    def __str__(self):
        return f"{self.mode} → {self.chart} (#{self.order})"

    @property
    def effective_config(self) -> dict:
        """
        Merge default_config from the chart with any overrides defined here.
        """
        base = dict(self.chart.default_config or {})
        base.update(self.config_override or {})
        return base


class SidebarChartLink(BaseModel):
    """
    Configures dynamic sidebar menus and chart submenus.
    """

    menu_code = models.SlugField(
        max_length=50,
        default="charts",
        help_text="Stable menu code, e.g. 'charts', 'exposure', 'alerts'.",
    )
    menu_label = models.CharField(
        max_length=100,
        default="Charts",
        help_text="Top-level menu label shown in sidebar, e.g. 'Charts'.",
    )
    menu_icon = models.CharField(
        max_length=40,
        blank=True,
        default="grid",
        help_text="Feather icon name for this menu, e.g. 'grid', 'bar-chart-2'.",
    )
    chart = models.ForeignKey(
        DashboardChart,
        on_delete=models.CASCADE,
        related_name="sidebar_links",
        help_text="Chart target for this sidebar entry.",
    )
    label_override = models.CharField(
        max_length=200,
        blank=True,
        help_text="Optional submenu label. If blank, chart label is used.",
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text="Order of submenu items within the same top-level menu.",
    )

    class Meta:
        db_table = "sidebar_chart_links"
        ordering = ["menu_code", "order", "id"]
        unique_together = [("menu_code", "chart")]
        verbose_name = "Sidebar Chart"
        verbose_name_plural = "Sidebar Charts"

    def __str__(self):
        return f"{self.menu_label} -> {self.display_label}"

    @property
    def display_label(self) -> str:
        return self.label_override or self.chart.label

    def clean(self):
        reserved = {"dashboard", "ipcc-dashboard", "risk-charts"}
        if (self.menu_code or "").strip().lower() in reserved:
            raise ValidationError({"menu_code": "This menu code is reserved by built-in sidebar menus."})


class AdminMenuMaster(BaseModel):
    """
    Data-driven definition of the left-sidebar menu, manageable from the admin
    instead of being hardcoded in templates. Supports three node types:
    a top-level expandable Parent, a top-level clickable Item, and a Submenu
    child nested under a Parent.

    Inherits status/created_at/updated_at/deleted_at/soft_delete from BaseModel.
    NOTE: BaseModel status convention is 1=Active, 0=Inactive, 2=Deleted.
    """

    class MenuType(models.IntegerChoices):
        PARENT = 0, "Parent (expandable group)"
        ITEM = 1, "Clickable item (top-level link)"
        SUBMENU = 2, "Submenu item (child of a parent)"

    menu_name = models.CharField(
        max_length=100,
        verbose_name="Menu name",
        help_text="Public label shown in the sidebar, e.g. 'Dashboard', 'External Resources'.",
    )
    menu_route = models.CharField(
        max_length=2048,
        blank=True,
        default="",
        verbose_name="Menu route",
        help_text="Django URL name (e.g. 'dashboard'), an absolute path "
                  "('/risk-charts/...'), or a full URL (https://...). "
                  "Leave blank for Parent groups that only expand.",
    )
    menu_icon = models.CharField(
        max_length=40,
        blank=True,
        default="",
        verbose_name="Menu icon",
        help_text="Feather icon name, e.g. 'home', 'activity', 'external-link'. "
                  "Used for top-level Parent/Item nodes.",
    )
    menu_type = models.SmallIntegerField(
        choices=MenuType.choices,
        default=MenuType.ITEM,
        verbose_name="Menu type",
        help_text="Parent = expandable group, Item = top-level clickable link, "
                  "Submenu = child link nested under a Parent.",
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="children",
        limit_choices_to={"menu_type": MenuType.PARENT},
        verbose_name="Parent menu",
        help_text="Required for Submenu items: the Parent (expandable) menu they belong to.",
    )
    open_in_new_tab = models.BooleanField(
        default=False,
        verbose_name="Open in new tab",
        help_text="Open the route in a new browser tab (useful for external links).",
    )
    badge = models.CharField(
        max_length=20,
        blank=True,
        default="",
        verbose_name="Badge",
        help_text="Optional small label shown next to the menu name, e.g. 'Future'. "
                  "A badge also greys the item out and makes it unclickable.",
    )
    note = models.CharField(
        max_length=40,
        blank=True,
        default="",
        verbose_name="Note",
        help_text="Optional label shown next to the menu name, e.g. 'Demo'. Looks "
                  "like a badge but leaves the item clickable.",
    )
    order = models.PositiveIntegerField(
        default=0,
        verbose_name="Order",
        help_text="Sort order within the same level (lower numbers show first).",
    )

    class Meta:
        db_table = "admin_menu_master"
        ordering = ["order", "id"]
        verbose_name = "Admin Menu"
        verbose_name_plural = "Admin Menu Master"

    def __str__(self):
        if self.parent_id:
            return f"{self.parent.menu_name} -> {self.menu_name}"
        return self.menu_name

    def clean(self):
        if self.menu_type == self.MenuType.SUBMENU and not self.parent_id:
            raise ValidationError({"parent": "Submenu items must have a parent menu."})
        if self.menu_type != self.MenuType.SUBMENU and self.parent_id:
            raise ValidationError({"parent": "Only Submenu items can have a parent."})
        if self.pk and self.parent_id == self.pk:
            raise ValidationError({"parent": "A menu cannot be its own parent."})


class PathogenQuerySpec(BaseModel):
    """
    Admin-managed query definition for syncing pathogen concentration data from the source API.
    """

    TIME_SCALE_CHOICES = [
        ("daily", "Daily"),
    ]

    name = models.CharField(max_length=200, unique=True)
    plant = models.SlugField(max_length=100, help_text="Source plant identifier, e.g. 'lettuce'.")
    pathogen = models.SlugField(max_length=100, help_text="Source pathogen identifier, e.g. 'salmonella'.")
    nuts_code = models.CharField(max_length=32, help_text="NUTS code, e.g. 'AL' or 'NL42'.")
    start_date = models.DateField()
    end_date = models.DateField()
    time_scale = models.CharField(max_length=20, choices=TIME_SCALE_CHOICES, default="daily")
    last_synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "pathogen_query_specs"
        ordering = ["name"]
        verbose_name = "Pathogen query spec"
        verbose_name_plural = "Pathogen query specs"
        constraints = [
            models.UniqueConstraint(
                fields=["plant", "pathogen", "nuts_code", "start_date", "end_date", "time_scale"],
                name="uq_pathogen_query_spec_scope",
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValidationError({"end_date": "End date must be on or after start date."})


class GrowthPotentialLookup(BaseModel):
    """
    A(T) samples for one crop + hazard model, harvested from the source API.

    The source model is deterministic in temperature: the same T always yields
    the same 72-hour curve (verified cross-region to 0.04%). So instead of
    storing millions of curves, we keep a few thousand (temperature, AUC)
    samples per model and interpolate. AUC follows the WP4 FSKX spec: the
    left Riemann sum of max(0, y(t) - y0) up to t_eval_hours.

    t_eval is calibration data, not code: 48 h keeps cold days above zero while
    halving the saturation plateau warm days spend inside the source's fixed
    72-hour horizon. Changing it means re-running build_growth_potential_lookup.
    """

    plant = models.SlugField(max_length=100)
    pathogen = models.SlugField(max_length=100, help_text="Spelled as stored on the records/specs.")
    model_id = models.CharField(max_length=256, blank=True, default="")
    model_title = models.CharField(max_length=512, blank=True, default="")
    y0 = models.FloatField(help_text="Standardised initial model level, read from the curves.")
    horizon_hours = models.FloatField(help_text="Length of the curve the source API returns.")
    t_eval_hours = models.FloatField(default=48.0)
    samples = models.JSONField(help_text="Sorted [temperature_c, auc] pairs at t_eval_hours.")
    t_min = models.FloatField()
    t_max = models.FloatField()
    # Below this temperature the index is stored as 0. The source model's curve
    # is extrapolated below its valid range and, for Listeria, climbs back to
    # about 50 by -10 °C; the floor is where the sampled curve bottoms out on the
    # cold side (about 5 °C for both current models). None when the sampled
    # curve only rises with temperature.
    t_floor = models.FloatField(null=True, blank=True)
    sample_count = models.IntegerField(default=0)
    built_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "growth_potential_lookups"
        verbose_name = "Growth potential lookup"
        verbose_name_plural = "Growth potential lookups"
        constraints = [
            models.UniqueConstraint(fields=["plant", "pathogen"], name="uq_growth_lookup_pair"),
        ]

    def __str__(self):
        return f"A(T) {self.plant} · {self.pathogen} (t_eval {self.t_eval_hours:g}h, {self.sample_count} samples)"


class PathogenConcentrationRecord(BaseModel):
    """
    Local cache of daily pathogen concentration query results from the source API.
    """

    # The app's lookups filter plant + pathogen + nuts_code (+ date range), which
    # the composite unique constraint below serves; single-column indexes on those
    # three fields only added bulk. The admin filters by region without a crop,
    # which needs the region-first index in Meta.indexes instead.
    plant = models.SlugField(max_length=100)
    pathogen = models.SlugField(max_length=100)
    nuts_code = models.CharField(max_length=32)
    observed_on = models.DateField(db_index=True)
    source_time = models.CharField(max_length=64, blank=True, default="")
    source_period = models.CharField(max_length=64, blank=True, default="")
    pathogen_model_value = models.FloatField(null=True, blank=True)
    temperature_c = models.FloatField(null=True, blank=True)
    # Fixed-window AUC growth-potential index (WP4 FSKX spec), computed from the
    # model curve at ingest or backfilled from temperature_c via the lookup.
    growth_potential_auc = models.FloatField(null=True, blank=True)
    # The per-day model curve ("outcome") and the raw API item ("source_payload")
    # were stored here until 2026-09: ~4 KB per row that nothing read, i.e. 94% of
    # the table. Only the curve's final value (pathogen_model_value) is kept.
    provenance_model_id = models.CharField(max_length=128, blank=True, default="")
    provenance_model_title = models.CharField(max_length=512, blank=True, default="")
    provenance_variable_name = models.CharField(max_length=128, blank=True, default="")
    provenance_fetched_at_ms = models.BigIntegerField(null=True, blank=True)

    class Meta:
        db_table = "pathogen_concentration_records"
        ordering = ["observed_on"]
        verbose_name = "Pathogen concentration record"
        verbose_name_plural = "Pathogen concentration records"
        constraints = [
            models.UniqueConstraint(
                fields=["plant", "pathogen", "nuts_code", "observed_on"],
                name="uq_pathogen_record_scope_day",
            ),
        ]
        indexes = [
            # Region first, then the date the admin and the charts sort by.
            # Without it, filtering by region has to walk the whole observed_on
            # index backwards: 28k buffer reads to return 50 rows locally, and
            # far worse in production. The unique constraint above cannot serve
            # these queries because it leads with plant.
            models.Index(fields=["nuts_code", "-observed_on"], name="idx_pcr_region_observed"),
        ]

    def __str__(self):
        return f"{self.plant}/{self.pathogen}/{self.nuts_code} @ {self.observed_on}"


class CardinalGrowthMonthly(models.Model):
    """
    Monthly mean of the cardinal-model (Rosso 1993) growth response per region,
    derived from the daily temperatures on PathogenConcentrationRecord by the
    `build_cardinal_growth` command. It lets the Europe growth map step through
    decades without aggregating the record table on every request. Derived
    data, rebuilt wholesale, so no BaseModel status or timestamps.
    """

    index_key = models.SlugField(max_length=40, help_text="Key in lumenix.services.cardinal_growth.INDICES, e.g. 'ecoli'.")
    nuts_code = models.CharField(max_length=32)
    month = models.DateField(help_text="First day of the month.")
    mu_mean = models.FloatField(help_text="Mean of the daily relative growth rate mu(T)/mu_opt, 0-1.")
    temperature_mean = models.FloatField(help_text="Mean daily air temperature, °C.")
    days = models.PositiveSmallIntegerField(help_text="Days with a temperature in the month.")

    class Meta:
        db_table = "cardinal_growth_monthly"
        verbose_name = "Cardinal growth (monthly)"
        verbose_name_plural = "Cardinal growth (monthly)"
        constraints = [
            models.UniqueConstraint(fields=["index_key", "nuts_code", "month"], name="uq_cardinal_growth_month"),
        ]
        indexes = [
            # The map reads one index over a range of months, all regions at once.
            models.Index(fields=["index_key", "month"], name="idx_cardinal_growth_month"),
        ]

    def __str__(self):
        return f"{self.index_key}/{self.nuts_code} {self.month:%Y-%m}: {self.mu_mean:.3f}"


class SavedSituation(BaseModel):
    """
    A named, reusable set of assessment inputs (V2 design 03-assessment),
    stored per user. Saving a situation does not run an assessment.
    """

    class Purpose(models.TextChoices):
        ASSESS = "assess", "Assess my situation"
        CLIMATE_HISTORY = "climate_history", "Explore climate history"
        CLIMATE_FUTURE = "climate_future", "Explore future climate"

    class Resolution(models.TextChoices):
        YEARLY = "yearly", "Yearly"
        MONTHLY = "monthly", "Monthly"
        WEEKLY = "weekly", "Weekly"
        DAILY = "daily", "Daily"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_situations")
    name = models.CharField(max_length=120)
    purpose = models.CharField(max_length=32, choices=Purpose.choices, default=Purpose.ASSESS)

    location_label = models.CharField(max_length=255, blank=True, default="")
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    nuts2_code = models.CharField(max_length=16, blank=True, default="", help_text="Resolved NUTS2 code, e.g. NL42")
    nuts2_name = models.CharField(max_length=255, blank=True, default="")

    crop = models.ForeignKey(Concept, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    hazard = models.ForeignKey(Concept, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    start_date = models.DateField()
    end_date = models.DateField()
    resolution = models.CharField(max_length=16, choices=Resolution.choices, default=Resolution.MONTHLY)

    model_uuid = models.CharField(max_length=64, blank=True, default="", help_text="Chosen source model (ScioModel.external_id / provenance UUID).")
    model_name = models.CharField(max_length=512, blank=True, default="")

    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "saved_situations"
        ordering = ["-last_used_at", "-updated_at"]

    def __str__(self):
        return f"{self.name} ({self.user})"

    def label(self, field, lang="en"):
        concept = getattr(self, field, None)
        if not concept:
            return ""
        payload = concept.pref_label or {}
        return payload.get(lang) or payload.get("en") or next(iter(payload.values()), "")

    @property
    def crop_label(self):
        return self.label("crop")

    @property
    def hazard_label(self):
        return self.label("hazard")


class AssessmentRun(BaseModel):
    """
    One request with frozen inputs and a stored outcome snapshot (V2 design 04).
    Opening a run shows its snapshot without re-fetching; "Run again" creates a
    new run linked to this one. Not a tamper-proof audit record.
    """

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        NO_DATA = "no_data", "No data"
        FAILED = "failed", "Failed"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assessment_runs")
    situation = models.ForeignKey(SavedSituation, null=True, blank=True, on_delete=models.SET_NULL, related_name="runs")
    parent_run = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="reruns")

    name = models.CharField(max_length=120)
    purpose = models.CharField(max_length=32, choices=SavedSituation.Purpose.choices, default=SavedSituation.Purpose.ASSESS)
    location_label = models.CharField(max_length=255, blank=True, default="")
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    nuts2_code = models.CharField(max_length=16, blank=True, default="")
    nuts2_name = models.CharField(max_length=255, blank=True, default="")
    crop = models.ForeignKey(Concept, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    hazard = models.ForeignKey(Concept, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    crop_label = models.CharField(max_length=255, blank=True, default="")
    hazard_label = models.CharField(max_length=255, blank=True, default="")
    start_date = models.DateField()
    end_date = models.DateField()
    resolution = models.CharField(max_length=16, choices=SavedSituation.Resolution.choices, default=SavedSituation.Resolution.MONTHLY)
    model_uuid = models.CharField(max_length=64, blank=True, default="")
    model_name = models.CharField(max_length=512, blank=True, default="")

    run_status = models.CharField(max_length=16, choices=Status.choices, default=Status.COMPLETED)
    snapshot = models.JSONField(default=dict, blank=True, help_text="Stored outcome: series, stats, provenance, limitations.")

    class Meta:
        db_table = "assessment_runs"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.run_code} {self.name}"

    @property
    def run_code(self):
        return f"AS-{self.id:03d}" if self.id else "AS-new"

    @property
    def version(self):
        """1 for an original run, +1 for each rerun in the chain."""
        # Ids only: loading each earlier run would also load all its chart points.
        n, parent_id = 1, self.parent_run_id
        while parent_id:
            n += 1
            parent_id = AssessmentRun.objects.filter(pk=parent_id).values_list("parent_run_id", flat=True).first()
        return n


class AmbraMessage(models.Model):
    """One turn of the Ask Ambra conversation about an assessment run, kept per user."""

    class Role(models.TextChoices):
        USER = "user", "User"
        AMBRA = "ambra", "Ambra"

    run = models.ForeignKey(AssessmentRun, on_delete=models.CASCADE, related_name="ambra_messages")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ambra_messages")
    role = models.CharField(max_length=8, choices=Role.choices)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ambra_messages"
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.role}: {self.content[:40]}"


class UserEvent(models.Model):
    """
    Append-only record of what a user did, for the T5.2 workshop evaluation.

    Deliberately not a BaseModel subclass: soft-delete and the active flag make
    no sense for a log, and active_objects would quietly hide rows.

    This only covers what the domain tables cannot already answer. Whether a
    situation was saved and reused, which crop/hazard/region combinations were
    tried and whether a run succeeded are all readable from SavedSituation and
    AssessmentRun, which carry created_at through BaseModel. What is missing
    there, and recorded here, is whether the form was reached at all, where the
    participant stalled, which validation errors blocked them, and whether they
    opened the charts or asked Ambra.
    """

    class Event(models.TextChoices):
        FORM_OPENED = "assessment.form_opened", "Assessment form opened"
        SUBMIT_REJECTED = "assessment.submit_rejected", "Assessment submit rejected"
        SITUATION_SAVED = "assessment.situation_saved", "Situation saved"
        RUN_CREATED = "assessment.run_created", "Run created"
        OUTCOME_VIEWED = "assessment.outcome_viewed", "Outcome viewed"
        OUTLOOK_VIEWED = "assessment.outlook_viewed", "Outlook viewed"
        OUTLOOK_EDITED = "assessment.outlook_edited", "Outlook windows changed"
        RUN_AGAIN = "assessment.run_again", "Run again"
        EXPORTED = "assessment.exported", "Run exported"
        SITUATIONS_LIST = "situations.list_viewed", "Saved situations viewed"
        SITUATION_REUSED = "situations.reused", "Saved situation reused"
        CHART_VIEWED = "chart.viewed", "Chart viewed"
        AMBRA_ASKED = "ambra.asked", "Ambra asked"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="events",
    )
    session_key = models.CharField(max_length=40, blank=True, default="")
    cohort = models.CharField(
        max_length=40,
        blank=True,
        default="",
        db_index=True,
        help_text="Copied from the user's profile when the event is written.",
    )
    event = models.CharField(max_length=64, choices=Event.choices, db_index=True)
    url_name = models.CharField(max_length=64, blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "user_events"
        ordering = ["-occurred_at"]
        verbose_name = "User event"
        verbose_name_plural = "User events"
        indexes = [
            models.Index(fields=["user", "occurred_at"], name="idx_event_user_time"),
            models.Index(fields=["event", "occurred_at"], name="idx_event_name_time"),
        ]

    def __str__(self):
        return f"{self.occurred_at:%Y-%m-%d %H:%M} {self.event} ({self.user_id})"


class MitigationMeasure(models.Model):
    """
    One food-safety control measure taken from a published standard, so Ambra can
    answer "what do I do about it?" with something traceable.

    Deliberately NOT the source document's own wording: each row holds a short
    paraphrase plus the clause reference and a link, and the authoritative text
    stays with the publisher. That keeps the corpus clear of reproducing a
    standard wholesale, and a clause-level measure is a better retrieval unit
    than a page of PDF anyway.
    """

    class Stage(models.TextChoices):
        PRIMARY = "primary", "Primary production"
        HARVEST = "harvest", "Harvest and field handling"
        PROCESSING = "processing", "Packing and processing"
        STORAGE = "storage", "Storage and transport"
        CONSUMER = "consumer", "Retail and consumer"

    source_code = models.CharField(max_length=40, db_index=True,
                                   help_text="Standard reference, e.g. 'CXC 53-2003'.")
    source_title = models.CharField(max_length=300)
    source_url = models.URLField(max_length=500)
    source_licence = models.CharField(max_length=80, blank=True, default="",
                                      help_text="Licence name only, e.g. 'CC BY-NC 4.0'.")
    revision_year = models.PositiveSmallIntegerField(null=True, blank=True)

    clause = models.CharField(max_length=60, help_text="e.g. 'Annex III 3.3.2'.")
    heading = models.CharField(max_length=300)
    measure = models.TextField(help_text="One or two sentences, in our own words, "
                                         "describing what the clause requires.")

    stage = models.CharField(max_length=20, choices=Stage.choices, default=Stage.PRIMARY)
    commodities = models.JSONField(default=list, blank=True,
                                   help_text="Lowercase tags, e.g. ['lettuce', 'leafy vegetables']. "
                                             "Empty means it applies to any commodity.")
    hazards = models.JSONField(default=list, blank=True,
                               help_text="Lowercase tags, e.g. ['listeria monocytogenes']. "
                                         "Empty means it applies to any hazard.")
    temperature_related = models.BooleanField(
        default=False,
        help_text="Set when the measure controls temperature or the cold chain - these are "
                  "the ones that answer a rising growth-potential chart.",
    )
    status = models.SmallIntegerField(default=1, help_text="1 = active, 0 = hidden.")

    class Meta:
        db_table = "mitigation_measures"
        ordering = ["source_code", "clause"]
        verbose_name = "Mitigation measure"
        verbose_name_plural = "Mitigation measures"
        constraints = [
            models.UniqueConstraint(fields=["source_code", "clause"],
                                    name="uniq_measure_source_clause"),
        ]

    def __str__(self):
        return f"{self.source_code} {self.clause} - {self.heading}"

    @property
    def citation(self):
        """How the measure should be referred to in an answer."""
        return f"{self.source_code}, {self.clause}"
