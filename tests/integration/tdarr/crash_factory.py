"""Wait after publication so the acceptance client can kill the container."""
import os
from pathlib import Path
from threading import Event

from encodeshelf import replacement
from encodeshelf.main import application as create_application


def application():
    approve = replacement.approve_replacement

    def interrupted_approval(settings, store, job_id, confirmation_id):
        def wait_after_publish(point):
            if point == "new_published":
                marker = Path(os.environ["ENCODESHELF_CONFIG"]).parent / ("published-" + job_id)
                marker.touch(exist_ok=False)
                Event().wait()
        return approve(settings, store, job_id, confirmation_id, wait_after_publish)

    replacement.approve_replacement = interrupted_approval
    return create_application()
