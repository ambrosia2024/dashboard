from django.db import migrations

# The run history has its own page now (/history/, URL name "history"); it used
# to be a tab of the saved-situations page.
ITEM = 1  # AdminMenuMaster.MenuType.ITEM
OLD, NEW = "/situations/?tab=history", "history"


def forwards(apps, schema_editor):
    Menu = apps.get_model("lumenix", "AdminMenuMaster")
    Menu.objects.filter(menu_route=OLD, menu_type=ITEM).update(menu_route=NEW)


def backwards(apps, schema_editor):
    Menu = apps.get_model("lumenix", "AdminMenuMaster")
    Menu.objects.filter(menu_route=NEW, menu_type=ITEM).update(menu_route=OLD)


class Migration(migrations.Migration):

    dependencies = [
        ("lumenix", "0053_userevent_outlook_events"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
