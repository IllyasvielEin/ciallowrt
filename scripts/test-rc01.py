#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run the RC01 unittest suite in a bounded set of isolated processes."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import io
from multiprocessing import get_context
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parents[1] / "tests/rc01"


def batches():
    files = {path.name for path in TESTS.rglob("test*.py")}
    # Start the long-running cases first. Keep the shell and ucode parity checks together.
    for group in (("test_runtime.py", "test_status.py"), ("test_netled.py",)):
        batch = [name for name in group if name in files]
        if batch:
            yield batch
            files.difference_update(batch)
    for name in sorted(files):
        yield [name]


def run(batch, verbose):
    loader = unittest.TestLoader()
    suite = unittest.TestSuite(loader.discover(str(TESTS), pattern=name) for name in batch)
    log = io.StringIO()
    result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    ok = result.wasSuccessful()
    output = log.getvalue() if verbose or not ok else "".join(
        f"{test} skipped: {reason}\n" for test, reason in result.skipped)
    return result.testsRun, len(result.skipped), ok, output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    parser.add_argument("-j", "--jobs", type=int, choices=range(1, 5), default=min(4, cpus or 1))
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    start = time.monotonic()
    total = skipped = 0
    success = True
    with ProcessPoolExecutor(max_workers=args.jobs, mp_context=get_context("spawn")) as pool:
        jobs = [pool.submit(run, batch, args.verbose) for batch in batches()]
        for job in as_completed(jobs):
            count, skips, ok, output = job.result()
            total += count
            skipped += skips
            success &= ok
            sys.stderr.write(output)
    if not total:
        sys.exit("No tests discovered")
    print(f"Ran {total} tests in {time.monotonic() - start:.3f}s", file=sys.stderr)
    print(f"{'OK' if success else 'FAILED'} (skipped={skipped})", file=sys.stderr)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
