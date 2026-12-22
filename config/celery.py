# config/celery.py

from __future__ import absolute_import, unicode_literals

import os
from celery import Celery
from celery.signals import worker_shutting_down

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("config")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@app.task(bind=True)
def debug_task(self):
    print(f"Request: {self.request!r}")


@worker_shutting_down.connect
def release_pathogen_sync_lock(**_kwargs):
    """Drop the sync locks this worker may hold when it stops.

    The locks live in Redis, so unlike the old per-container file cache they
    outlive the container. Without this, a `docker stop` mid-run leaves them
    held for their full TTL: every beat tick silently returns
    {"skipped": "already running"}, and every admin sync button says
    "already running or queued".

    The admin lock is shared with the vocabulary, NUTS and model syncs, which
    run synchronously in the web process. It is only dropped here when its
    value says a pathogen batch (which runs on this worker) holds it.

    Imports are deferred to keep Django out of module import time.
    """
    try:
        from django.core.cache import cache
        from lumenix.tasks import (
            ADMIN_SYNC_LOCK_KEY, ADMIN_SYNC_PATHOGEN_LABEL, PATHOGEN_AUTO_SYNC_LOCK_KEY,
        )

        cache.delete(PATHOGEN_AUTO_SYNC_LOCK_KEY)
        if cache.get(ADMIN_SYNC_LOCK_KEY) == ADMIN_SYNC_PATHOGEN_LABEL:
            cache.delete(ADMIN_SYNC_LOCK_KEY)
    except Exception:  # shutdown path must never raise
        pass
