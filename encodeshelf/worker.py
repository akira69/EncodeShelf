"""The service lifespan owns a single worker. All operation state is in SQLite."""
import logging
import threading
import time

from . import catalog, integrations, queue, replacement


def run(settings,store,stop:threading.Event):
    from .previews import recover_abandoned_previews
    recover_abandoned_previews(store)
    next_scan=0
    while not stop.is_set():
        if time.monotonic()>=next_scan:
            for key in settings.roots:
                if stop.is_set():
                    return
                try:
                    catalog.scan_root(settings,store,key)
                except Exception:
                    logging.exception("Catalog scan failed for root %s",key)
            next_scan=time.monotonic()+900
        try:
            with store.transaction() as db:
                jobs=db.execute("""SELECT j.id FROM jobs j JOIN replacement_journals r ON r.job_id=j.id
                     WHERE r.phase NOT IN ('conflict','cleanup_complete') AND j.state='replacing'""").fetchall()
            for job in jobs:
                replacement.reconcile_replacement(settings,store,job["id"])
            with store.transaction() as db:
                pending=db.execute("SELECT id FROM jobs WHERE state='verifying' ORDER BY created_at LIMIT 1").fetchone()
            if pending:
                integrations.verify_jellyfin(settings,store,pending["id"])
            queue.retry_discard_cleanup(settings,store)
            queue.tick_jobs(settings,store)
        except Exception:
            logging.exception("EncodeShelf background work failed")
        stop.wait(2)
