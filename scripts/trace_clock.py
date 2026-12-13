"""Bounded 60 Hz test clock. Each byte represents one elapsed slot."""

import os
import time


def main():
    start = time.perf_counter()
    emitted = 0
    while emitted < 60 * 45:
        remaining = start + emitted / 60 - time.perf_counter()
        if remaining > 0:
            time.sleep(remaining)
        due = min(60 * 45, int((time.perf_counter() - start) * 60) + 1)
        if due > emitted:
            # No timestamps or sample data. The receiver drops stale slots.
            emitted += os.write(1, b"." * (due - emitted))


if __name__ == "__main__":
    main()
