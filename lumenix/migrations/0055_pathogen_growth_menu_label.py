from django.db import migrations

# The sidebar entry wrapped onto two lines ("Pathogen growth in Europe" plus a
# DEMO pill). Shorter name, no pill; the page header keeps its own Demo marker.
ITEM = 1  # AdminMenuMaster.MenuType.ITEM
ROUTE = "pathogen-growth"


def forwards(apps, schema_editor):
    Menu = apps.get_model("lumenix", "AdminMenuMaster")
    Menu.objects.filter(menu_route=ROUTE, menu_type=ITEM).update(menu_name="Pathogen growth", note="")


def backwards(apps, schema_editor):
    Menu = apps.get_model("lumenix", "AdminMenuMaster")
    Menu.objects.filter(menu_route=ROUTE, menu_type=ITEM).update(menu_name="Pathogen growth in Europe", note="demo")


class Migration(migrations.Migration):

    dependencies = [
        ("lumenix", "0054_history_menu_route"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
