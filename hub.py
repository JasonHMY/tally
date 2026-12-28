#!/usr/bin/python3
"""Isolated Unix socket entry point for the Tally hub."""

import os
import sys

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from tally.hub import main

        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        sys.exit(1)
