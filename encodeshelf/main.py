import os
from pathlib import Path

from .api import create_app
from .config import load_config


def application():
    return create_app(load_config(Path(os.environ["ENCODESHELF_CONFIG"])), run_worker=True)
