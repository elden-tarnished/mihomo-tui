"""Module entrypoint for `python -m mihomo_tui`."""

import sys

from .app import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
