#!/usr/bin/env python3
"""Run the collector from a checkout, including with python -I."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

if __name__ == "__main__":
    if "--when-due" in sys.argv:  # most such starts have nothing to do: load little until that is known
        from tally import due
        sys.exit(due.main(sys.argv[1:]))
    from tally.collect import main
    sys.exit(main())
