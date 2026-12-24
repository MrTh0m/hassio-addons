import os
import sys
import tempfile
from pathlib import Path

# Avant tout import de l'application : pages de test sur 127.0.0.1, sans délai.
os.environ.update(NIDOJOB_ALLOW_PRIVATE="1", NIDOJOB_DELAY="0", NIDOJOB_NO_WORKER="1", NIDOJOB_PASSWORD="motdepasse-test",
                  NIDOJOB_DATA=tempfile.mkdtemp())
os.environ.pop("SUPERVISOR_TOKEN", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from tests.fake_sites import serve  # noqa: E402


@pytest.fixture(scope="session")
def web():
    server = serve()
    yield server
    server.shutdown()


@pytest.fixture
def store(tmp_path):
    from app.store import Store
    return Store(str(tmp_path / "t.db"))
