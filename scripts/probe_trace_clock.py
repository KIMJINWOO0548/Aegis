"""Observe the unmodified test clock in an isolated child, never a live worker."""

import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace


def probe(memory_only=False):
    spec = importlib.util.spec_from_file_location(
        "observed_clock", Path(__file__).with_name("trace_clock.py")
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Test clock not found")
    clock = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(clock)
    start = None
    writes = []

    def counter():
        nonlocal start
        stamp = time.perf_counter()
        if start is None:
            start = stamp
        return stamp

    def write(fd, data):
        if start is None or fd != 1:
            raise RuntimeError("Unexpected clock protocol")
        begin = time.perf_counter()
        count = len(data) if memory_only else os.write(fd, data)
        end = time.perf_counter()
        if count < 1:
            raise RuntimeError("Clock pipe stalled")
        writes.append([count, (begin - start) * 1000, (end - start) * 1000])
        return count

    # Substitute only this private module's bindings. Keep the process-wide
    # time and os modules intact. No metadata is interleaved with clock bytes.
    clock.time = SimpleNamespace(perf_counter=counter, sleep=time.sleep)
    clock.os = SimpleNamespace(write=write)
    clock.main()
    json.dump(writes, sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--memory"]):
        raise SystemExit("Expected no arguments or --memory")
    probe(memory_only=bool(sys.argv[1:]))
