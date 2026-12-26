#!/usr/bin/env python3
"""Smoke-test CLI parity, worker concurrency, cancellation and exec fallback."""

import argparse
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time


def check_cli(lean, client, broker):
    success = b"#eval (20 + 22 : Nat)\n"
    failure = b'example : Nat := "a"\n'
    for program, status, extra_env in (
        (success, 0, {}),
        (failure, 1, {}),
        (success, 0, {"LD_BIND_NOW": "1"}),
    ):
        args = [lean, "--stdin"]
        options = {
            "input": program,
            "capture_output": True,
            "timeout": 60,
            "env": {**os.environ, **extra_env},
        }
        direct = subprocess.run(args, **options)
        worker = subprocess.run([client, *args], pass_fds=(broker,), **options)
        expected = (direct.returncode, direct.stdout, direct.stderr)
        actual = (worker.returncode, worker.stdout, worker.stderr)
        if direct.returncode != status or actual != expected:
            raise RuntimeError(f"CLI parity failed\nstock: {expected}\nworker: {actual}")


def parent_pid(pid):
    status = Path(f"/proc/{pid}/status").read_text()
    return next(int(line.split()[1]) for line in status.splitlines() if line.startswith("PPid:"))


def check_cancellation(lean, client, broker):
    with tempfile.TemporaryDirectory(prefix="lean-worker-smoke-") as directory:
        source = Path(directory) / "Cancel.lean"
        source.write_text(
            "def main : IO Unit := do\n"
            "  IO.println (← IO.Process.getPID)\n"
            "  (← IO.getStdout).flush\n"
            "  IO.sleep 120000\n"
        )
        clients = []
        children = []
        try:
            for _ in range(2):
                clients.append(subprocess.Popen(
                    [client, lean, "--run", source.name],
                    cwd=directory,
                    pass_fds=(broker,),
                    stdout=subprocess.PIPE,
                ))
            for process in clients:
                if not select.select([process.stdout], [], [], 90)[0]:
                    raise RuntimeError("Lean did not report its PID")
                children.append(int(process.stdout.readline()))
            parents = {parent_pid(pid) for pid in children}
            if len(parents) != 2 or os.getpid() in parents:
                raise RuntimeError("expected one running Lean child in each of two workers")
        finally:
            for process in clients:
                process.kill()
            for process in clients:
                process.wait(timeout=5)
                process.stdout.close()

        deadline = time.monotonic() + 10
        while any(Path(f"/proc/{pid}").exists() for pid in children):
            if time.monotonic() >= deadline:
                raise RuntimeError(f"cancellation left a Lean process running: {children}")
            time.sleep(0.05)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lean", type=Path, help="dynamically linked Lean executable")
    parser.add_argument("--in-pool", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    lean = args.lean.resolve()
    if args.in_pool:
        client = os.environ["LEAN_TEST_WORKER_CLIENT"]
        broker = int(os.environ["LEAN_TEST_WORKER_FD"])
        check_cli(lean, client, broker)
        check_cancellation(lean, client, broker)
        return

    script = Path(__file__).resolve()
    result = subprocess.run(
        [
            sys.executable, script.with_name("lean_workers.py"),
            "--lean", lean, "--workers", "2", "--",
            sys.executable, script, lean, "--in-pool",
        ],
        stderr=subprocess.PIPE,
        text=True,
    )
    sys.stderr.write(result.stderr)
    if result.returncode or "Lean workers completed 4 invocations" not in result.stderr.splitlines():
        raise RuntimeError("expected four worker invocations and one exec fallback")
    print("Lean CLI parity, two concurrent workers, cancellation, and exec fallback passed")


if __name__ == "__main__":
    main()
