"""Tally test suite (zero third-party dependencies)."""

import os
from pathlib import Path

os.environ["TALLY_HUB_CONFIG"] = str(Path(__file__).parent / "hub.json")  # not the one of whoever runs this
