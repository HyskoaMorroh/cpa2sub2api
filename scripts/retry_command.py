#!/usr/bin/env python3
"""Run one command with bounded backoff retries.

Used only for the cpa-injector ``npm run build`` step: cloning the pinned
upstream modules from GitHub occasionally fails with transient TLS/network
errors. Tests and verification commands are deliberately never retried so a
real regression cannot be hidden by a retry loop.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from typing import Callable, Optional, Sequence


def run_with_retries(
    command: Sequence[str],
    *,
    cwd: Optional[str] = None,
    retries: int = 3,
    backoff_seconds: float = 10.0,
    sleep: Callable[[float], None] = time.sleep,
    runner: Callable[..., object] = subprocess.run,
    echo: Callable[[str], None] = lambda message: print(message, file=sys.stderr, flush=True),
) -> int:
    """Execute ``command`` and retry only non-zero exits, at most ``retries`` extra times."""
    if not command:
        raise ValueError("command is required")
    if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
        raise ValueError("retries must be a non-negative integer")
    if backoff_seconds < 0:
        raise ValueError("backoff seconds must not be negative")
    attempts = retries + 1
    rendered = " ".join(str(part) for part in command)
    for attempt in range(1, attempts + 1):
        echo("retry-command: attempt %d/%d: %s" % (attempt, attempts, rendered))
        try:
            result = runner(list(command), cwd=cwd)
        except OSError as error:
            echo("retry-command: could not start command (%s)" % type(error).__name__)
            return 127
        code = int(getattr(result, "returncode", 1))
        if code == 0:
            echo("retry-command: succeeded on attempt %d/%d" % (attempt, attempts))
            return 0
        if attempt == attempts:
            echo("retry-command: failed after %d attempt(s) with exit code %d" % (attempts, code))
            return code
        delay = backoff_seconds * attempt
        echo("retry-command: attempt %d failed with exit code %d; retrying in %ss"
             % (attempt, code, delay))
        sleep(delay)
    return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a command with up to N backoff retries (for transient network build failures).")
    parser.add_argument("--retries", type=int, default=3,
                        help="number of retries after the first attempt (default 3)")
    parser.add_argument("--backoff-seconds", type=float, default=10.0,
                        help="base backoff in seconds; attempt N waits N * base (default 10)")
    parser.add_argument("--cwd", default=".", help="working directory for the command")
    parser.add_argument("command", nargs=argparse.REMAINDER,
                        help="command to run, optionally after --")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("a command is required after --")
    if args.retries < 0:
        parser.error("--retries must not be negative")
    if args.backoff_seconds < 0:
        parser.error("--backoff-seconds must not be negative")
    return run_with_retries(command, cwd=args.cwd, retries=args.retries,
                            backoff_seconds=args.backoff_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
