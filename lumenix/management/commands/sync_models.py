from django.core.management.base import BaseCommand

from lumenix.services.models_sync import sync_models


class Command(BaseCommand):
    help = "Sync models from /api/models."

    def handle(self, *args, **opts):
        result = sync_models()
        self.stdout.write(self.style.SUCCESS(f"Models sync: {result}"))
