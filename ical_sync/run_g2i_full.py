#!/usr/bin/env python3
"""Entry point for the verbatim GCal -> CalDAV mirror (full mode)."""
from .g2i import main


def run():
    main(force_full=True)


if __name__ == "__main__":
    run()
