#!/usr/bin/env python3
"""Run the collector from a checkout, including with python -I."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tally.collect import main

if __name__ == "__main__":
    sys.exit(main())
