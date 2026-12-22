from django.db import migrations, models


def cold_floor(samples):
    """Same rule as lumenix.services.growth_potential.cold_floor, copied so the
    migration does not depend on application code."""
    if not samples:
        return None
    peak = max(range(len(samples)), key=lambda i: samples[i][1])
    cold = samples[:peak + 1]
    if len(cold) < 2:
        return None
    low_value = min(point[1] for point in cold)
    warmest_low = max(i for i in range(len(cold)) if cold[i][1] <= low_value + 1e-9)
    if warmest_low == 0:
        return None
    return round(cold[warmest_low][0], 2)


def forwards(apps, schema_editor):
    Lookup = apps.get_model("lumenix", "GrowthPotentialLookup")
    for lookup in Lookup.objects.all():
        lookup.t_floor = cold_floor(sorted(lookup.samples or []))
        lookup.save(update_fields=["t_floor"])


class Migration(migrations.Migration):

    dependencies = [
        ("lumenix", "0055_pathogen_growth_menu_label"),
    ]

    operations = [
        migrations.AddField(
            model_name="growthpotentiallookup",
            name="t_floor",
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
