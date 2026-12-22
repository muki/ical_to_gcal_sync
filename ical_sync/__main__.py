"""Allow ``python -m ical_sync <job>``."""
import sys

JOBS = {
    "i2g": "ical_sync.run_i2g",
    "g2i": "ical_sync.run_g2i",
    "g2i_full": "ical_sync.run_g2i_full",
}

def main():
    if len(sys.argv) < 2 or sys.argv[1] not in JOBS:
        print("usage: python -m ical_sync {%s}" % "|".join(JOBS), file=sys.stderr)
        sys.exit(2)
    import runpy
    runpy.run_module(JOBS[sys.argv[1]], run_name="__main__")

if __name__ == "__main__":
    main()
