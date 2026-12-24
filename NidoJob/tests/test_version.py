import re
from pathlib import Path

from app import VERSION

ROOT = Path(__file__).resolve().parent.parent


def test_versions_alignees():
    assert re.search(r'^version: "(.+)"', (ROOT / "config.yaml").read_text(), re.M)[1] == VERSION
    assert re.search(r"^## (\S+)", (ROOT / "CHANGELOG.md").read_text(), re.M)[1] == VERSION
