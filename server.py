#!/usr/bin/env python3
"""Tally on one machine: read its logs and show the page on localhost. `hub.py` is the page for all machines."""

from tally.http_server import main

if __name__ == "__main__":
    main()
