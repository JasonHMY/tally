"""Tally test suite (zero third-party dependencies)."""

import os
import re
import socket
import tempfile
from pathlib import Path

if os.environ.get("TALLY_RECONCILE") != "1":  # which asks for the logs of whoever runs it
    # Every other test has a home folder of its own, an empty one, and none of the variables that the program reads.
    for _file in (Path(__file__).resolve().parents[1] / "tally").rglob("*.py"):
        for _name in re.findall(r"""["']([A-Z][A-Z0-9_]{5,})["']""", _file.read_text(encoding="utf-8")):
            os.environ.pop(_name, None)
    _home = tempfile.TemporaryDirectory()  # until the end of the run
    os.environ["HOME"] = _home.name
os.environ["TALLY_HUB_CONFIG"] = str(Path(__file__).parent / "hub.json")  # not the one of whoever runs this
# Python's HTTPServer asks for this machine's name before it listens. No test uses it, and on some Macs it takes half a minute.
socket.getfqdn = lambda name="": name or "test"
