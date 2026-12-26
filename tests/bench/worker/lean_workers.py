#!/usr/bin/env python3
"""Run a regression-test command with a pool of preloaded Linux Lean workers."""

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import select
import shlex
import socket
import subprocess
import sys
import tempfile


def compile_worker(directory):
    source = Path(__file__).with_name("lean_worker.c")
    client = directory / "client"
    preload = directory / "preload.so"
    compiler = shlex.split(os.environ.get("CC", "cc"))
    flags = ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", str(source)]
    subprocess.run([*compiler, *flags, "-o", client], check=True)
    subprocess.run(
        [
            *compiler, *flags, "-shared", "-fPIC", "-DLEAN_WORKER_PRELOAD",
            "-o", preload, "-ldl",
        ],
        check=True,
    )
    return client, preload


def stop_worker(worker):
    if worker.poll() is None:
        worker.terminate()
        try:
            worker.wait(timeout=2)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()


def start_worker(stack, lean, broker, counts, preload):
    read_fd, write_fd = os.pipe()
    try:
        try:
            worker = subprocess.Popen(
                [lean],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                start_new_session=True,
                pass_fds=(broker, counts, write_fd),
                env={
                    **os.environ,
                    "LD_PRELOAD": str(preload),
                    "LEAN_TEST_WORKER_BROKER_FD": str(broker),
                    "LEAN_TEST_WORKER_LAUNCHER_PID": str(os.getpid()),
                    "LEAN_TEST_WORKER_COUNTS_FD": str(counts),
                    "LEAN_TEST_WORKER_READY_FD": str(write_fd),
                },
            )
            stack.callback(stop_worker, worker)
        finally:
            os.close(write_fd)
        if not select.select([read_fd], [], [], 120)[0] or os.read(read_fd, 1) != b"R":
            raise RuntimeError(f"{lean} did not start a single-threaded Lean worker")
    finally:
        os.close(read_fd)


def run(lean, workers, command):
    if sys.platform != "linux" or not os.confstr("CS_GNU_LIBC_VERSION"):
        raise RuntimeError("the Lean regression worker requires Linux with glibc")
    with ExitStack() as stack:
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="lean-workers-", dir="/tmp")))
        client, preload = compile_worker(directory)
        counts = stack.enter_context(tempfile.TemporaryFile(dir=directory))
        broker, requester = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        stack.enter_context(broker)
        stack.enter_context(requester)
        for _ in range(workers):
            start_worker(stack, lean, broker.fileno(), counts.fileno(), preload)
        broker.close()
        result = subprocess.run(
            command,
            pass_fds=(requester.fileno(),),
            env={
                **os.environ,
                "LEAN_TEST_WORKER_FD": str(requester.fileno()),
                "LEAN_TEST_WORKER_CLIENT": str(client),
            },
        )
        print(f"Lean workers completed {counts.seek(0, os.SEEK_END)} invocations", file=sys.stderr)
        return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lean", required=True, type=Path, help="built Lean executable")
    parser.add_argument("--workers", required=True, type=int, help="size of the fork pool")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if args.workers < 1 or not command:
        parser.error("a positive worker count and test command are required")
    if not args.lean.is_file():
        parser.error(f"Lean executable does not exist: {args.lean}")
    try:
        status = run(args.lean.resolve(), args.workers, command)
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(125, f"lean_workers: {exc}\n")
    except KeyboardInterrupt:
        return 130
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    sys.exit(main())
