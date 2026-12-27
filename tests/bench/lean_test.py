#!/usr/bin/env python3
"""Run Lean tests through CTest with optional prebuilt test drivers."""

import argparse
import json
import os
from pathlib import Path
import re
import resource
import signal
import socket
import subprocess
import sys
import tempfile
import time


DRIVERS = {
    "docparse": "LEAN_TEST_DOCPARSE_DRIVER",
    "server_interactive": "LEAN_TEST_SERVER_DRIVER",
}
DOCPARSE_BATCH = "LEAN_TEST_DOCPARSE_BATCH"
WORKER_SUITES = ("elab", "elab_fail")
WORKER_ENV = ("LEAN_TEST_WORKER_CLIENT", "LEAN_TEST_WORKER_FD", "LEAN_TEST_WORKER_LEAN")
ELAB_SUITES = ("elab", "elab_bench", "elab_fail", "async/elab")
INIT_SNAPSHOT = "LEAN_HEADER_SNAPSHOT_INIT"
LEAN_SNAPSHOT = "LEAN_HEADER_SNAPSHOT_LEAN"
SNAPSHOT_FILES = {
    INIT_SNAPSHOT: "lean_header_init.snap",
    LEAN_SNAPSHOT: "lean_header_lean.snap",
}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="configured Lean stage build directory")
    parser.add_argument("--suite", choices=(*DRIVERS, "both", "elab", "all"), default="both")
    parser.add_argument("-R", "--regex", help="CTest test-name regular expression")
    parser.add_argument("-j", "--jobs", type=int, help="number of parallel CTest jobs")
    parser.add_argument("--ctest", default="ctest", help="CTest executable")
    parser.add_argument("--list", action="store_true", help="list matching test names")
    parser.add_argument("--junit", type=Path, help="write CTest JUnit XML to this path")
    parser.add_argument("--stock", action="store_true", help="use the stock test commands")
    parser.add_argument(
        "--batch-docparse", action="store_true", help="prepare docparse results in one Lean process"
    )
    parser.add_argument("--init-snapshot", action="store_true", help="prepare an Init header snapshot for elab")
    parser.add_argument("--lean-snapshot", action="store_true", help="prepare an import Lean header snapshot for elab")
    parser.add_argument("--snapshot-cache", type=Path, metavar="DIR", help="reuse local header snapshots from DIR")
    parser.add_argument("--workers", action="store_true", help="use a worker for eligible elab and elab_fail tests")
    parser.add_argument("--fail-fast", action="store_true", help="stop scheduling tests on first failure")
    parser.add_argument("--metrics", type=Path, help="write wall time, CPU time, and peak child RSS as JSON")
    args = parser.parse_args()
    if args.jobs is not None and args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.junit and args.metrics and args.junit.resolve() == args.metrics.resolve():
        parser.error("--junit and --metrics must use different paths")
    return args


def belongs_to(test, suite):
    return test.startswith(f"{suite}/")


def docparse_batch_files(tests, names, disabled):
    files = []
    for name in names:
        if not belongs_to(name, "docparse"):
            continue
        filename = name.partition("/")[2]
        path = tests / filename
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.txt", filename) or not path.is_file() or path.is_symlink():
            print(f"lean_test: {name!r} cannot be batched; running docparse tests individually", file=sys.stderr)
            return []
        if name not in disabled:
            files.append(filename)
    return list(dict.fromkeys(files))


def build_docparse_batch(docparse, stage, directory, files, env):
    lean = stage / "bin" / "lean"
    if not lean.is_file() or not os.access(lean, os.X_OK):
        raise ValueError(f"Lean executable unavailable: {lean}")
    output = directory / "docparse-results"
    output.mkdir(mode=0o700)
    subprocess.run(
        [
            "bash", "-ec", 'source ../util.sh; "$1" "${LEAN_LINTER_ARGS[@]}" --run run_test.lean --batch "${@:2}"',
            "docparse-batch", str(lean), str(output), *files,
        ],
        cwd=docparse,
        check=True,
        env={**env, "ASAN_OPTIONS": "detect_leaks=0"},
    )
    return output


def cmake_manages_snapshots(stage, names):
    if "build_lean_header_snapshots.sh" in names:
        return True
    cache = stage / "CMakeCache.txt"
    if cache.is_file():
        for line in cache.read_text().splitlines():
            if line.startswith("LEAN_HEADER_SNAPSHOTS:"):
                value = line.partition("=")[2].upper()
                false_values = {"", "0", "OFF", "FALSE", "NO", "N", "IGNORE", "NOTFOUND"}
                return value not in false_values and not value.endswith("-NOTFOUND")
    return False


def may_use_lean_header(test):
    working_directory = next(
        (prop["value"] for prop in test.get("properties", []) if prop["name"] == "WORKING_DIRECTORY"),
        None,
    )
    filename = test["name"].rsplit("/", 1)[-1]
    command = test.get("command")
    if (
        not isinstance(working_directory, str)
        or not Path(working_directory).is_absolute()
        or filename in {"", ".", ".."}
        or not command
        or len(command) < 2
        or command[-1] != filename
        or Path(command[-2]) != Path(working_directory) / "run_test.sh"
    ):
        return True
    source = Path(working_directory) / filename
    try:
        if not source.is_file():
            return True
        with source.open("rb") as handle:
            return handle.readline(len(b"import Lean\n")) in (b"import Lean\n", b"import Lean")
    except OSError:
        return True


def build_header_snapshots(tests, stage, directory, env, requested):
    lean = stage / "bin" / "lean"
    if not lean.is_file() or not os.access(lean, os.X_OK):
        raise ValueError(f"Lean executable unavailable: {lean}")
    paths = {name: str(directory / SNAPSHOT_FILES[name]) for name in requested}
    helper_flags = {
        (INIT_SNAPSHOT,): ["--init-only"],
        (LEAN_SNAPSHOT,): ["--lean-only"],
    }.get(tuple(requested), [])
    subprocess.run(
        [
            "bash", "-ec", 'source ./util.sh; source ./build_lean_header_snapshots.sh "$@"',
            "lean-header-snapshots", *helper_flags,
        ],
        cwd=tests,
        check=True,
        env={**env, **paths, "LEAN_HEADER_SNAPSHOT_BIN": str(lean), "LEAN_SYSROOT": str(stage)},
    )
    if not all(Path(path).is_file() for path in paths.values()):
        raise ValueError("snapshot builder did not produce all requested header snapshots")
    return paths


def run_with_worker(command, tests, stage, directory, env):
    if sys.platform != "linux":
        raise ValueError("--workers requires Linux")
    executable = directory / "lean_worker"
    source = tests / "bench" / "lean_worker.c"
    subprocess.run(["cc", "-O2", str(source), "-o", str(executable), "-ldl"], check=True, env=env)

    server_socket, client_socket = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    log_path = directory / "lean_worker.log"
    with server_socket, client_socket, log_path.open("wb") as log:
        server_fd = server_socket.fileno()
        client_fd = client_socket.fileno()
        worker = subprocess.Popen(
            [str(executable), "--serve-fd", str(server_fd), str(stage)],
            env=env, pass_fds=(server_fd,), start_new_session=True, stderr=log,
        )
        server_socket.close()
        try:
            deadline = time.monotonic() + 300
            while True:
                output = log_path.read_text(errors="replace")
                if worker.poll() is not None or time.monotonic() >= deadline:
                    raise ValueError(f"Lean worker failed to start: {output.strip() or 'no readiness signal'}")
                if "ready" in output.splitlines():
                    break
                time.sleep(0.025)
            return subprocess.run(
                command,
                env={
                    **env,
                    "LEAN_TEST_WORKER_CLIENT": str(executable),
                    "LEAN_TEST_WORKER_FD": str(client_fd),
                    "LEAN_TEST_WORKER_LEAN": str(stage / "bin" / "lean"),
                },
                pass_fds=(client_fd,),
            ).returncode
        finally:
            try:
                os.killpg(worker.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                worker.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(worker.pid, signal.SIGKILL)
                worker.wait()


def run(args):
    stage = args.stage.resolve()
    if not (stage / "CTestTestfile.cmake").is_file():
        raise ValueError(f"missing CTestTestfile.cmake in {stage}")
    ctest = [args.ctest, "--test-dir", str(stage)]
    suites = tuple(DRIVERS) if args.suite in ("both", "all") else (args.suite,)
    if args.suite == "elab":
        suites = ELAB_SUITES
    suite_regex = "^(" + "|".join(suites) + ")/"
    search = args.regex if args.regex is not None else (suite_regex if args.suite != "all" else None)
    intersect = args.suite != "all" and args.regex is not None

    discover = [*ctest, "--show-only=json-v1"]
    if search is not None:
        discover.extend(("-R", search))
    listing = subprocess.run(discover, check=True, stdout=subprocess.PIPE, text=True)
    discovered = json.loads(listing.stdout)["tests"]
    discovered_names = [test["name"] for test in discovered]
    names = discovered_names
    if intersect:
        names = [name for name in names if any(belongs_to(name, suite) for suite in suites)]

    if args.list:
        for name in names:
            print(name)
        return 0
    if not names:
        raise ValueError("no CTest tests match the selection")
    if intersect:
        help_text = subprocess.run(
            [args.ctest, "--help"], check=True, stdout=subprocess.PIPE, text=True
        ).stdout
        if "--tests-from-file" not in help_text:
            raise ValueError("combining --regex with this suite requires CTest 3.29 or newer")

    command = [*ctest, "--output-on-failure", "--no-tests=error"]
    if search is not None and not intersect:
        command.extend(("-R", search))
    if args.jobs is not None:
        command.extend(("--parallel", str(args.jobs)))
    if args.fail_fast:
        command.append("--stop-on-failure")
    if args.junit:
        args.junit.parent.mkdir(parents=True, exist_ok=True)
        command.extend(("--output-junit", str(args.junit.resolve())))

    env = os.environ.copy()
    for variable in (DOCPARSE_BATCH, *WORKER_ENV):
        env.pop(variable, None)
    builder = Path(__file__).resolve().with_name("build_test_driver.sh")
    tests = builder.parent.parent
    batch_requested = args.batch_docparse and not args.stock
    batch_files = []
    requested_snapshots = [
        variable
        for selected, variable in ((args.init_snapshot, INIT_SNAPSHOT), (args.lean_snapshot, LEAN_SNAPSHOT))
        if selected and not args.stock
    ]
    local_snapshots = []
    workers_requested = args.workers and not args.stock
    use_worker = False
    if batch_requested or requested_snapshots or workers_requested:
        disabled = {
            test["name"]
            for test in discovered
            if any(p["name"] == "DISABLED" and p["value"] for p in test.get("properties", []))
        }
        if workers_requested:
            use_worker = any(
                name not in disabled and any(belongs_to(name, suite) for suite in WORKER_SUITES)
                for name in names
            )
        if batch_requested:
            batch_files = docparse_batch_files(tests / "docparse", names, disabled)
        if requested_snapshots:
            elab_names = {
                name for name in names
                if name not in disabled and any(belongs_to(name, suite) for suite in ELAB_SUITES)
            }
            if elab_names and not cmake_manages_snapshots(stage, discovered_names):
                local_snapshots = requested_snapshots
                if LEAN_SNAPSHOT in local_snapshots and not any(
                    may_use_lean_header(test) for test in discovered if test["name"] in elab_names
                ):
                    local_snapshots = [name for name in local_snapshots if name != LEAN_SNAPSHOT]
    needed = []
    for suite, variable in DRIVERS.items():
        env.pop(variable, None)
        if suite == "docparse" and batch_requested:
            continue
        if not args.stock and any(belongs_to(name, suite) for name in names):
            needed.append((suite, variable))
    if not needed and not intersect and not batch_files and not local_snapshots and not use_worker:
        return subprocess.run(command, env=env).returncode

    with tempfile.TemporaryDirectory(prefix="lean-test-") as directory_name:
        directory = Path(directory_name)
        if intersect:
            selection = directory / "ctest-selection.txt"
            selection.write_text("\n".join(names) + "\n")
            command.extend(("--tests-from-file", str(selection)))
        for suite, variable in needed:
            output = directory / f"{suite}_driver"
            subprocess.run(["bash", str(builder), suite, str(stage), str(output)], check=True, env=env)
            if not output.is_file():
                raise ValueError(f"{builder.name} did not produce {output}")
            env[variable] = str(output)
        if batch_files:
            output = build_docparse_batch(tests / "docparse", stage, directory, batch_files, env)
            env[DOCPARSE_BATCH] = str(output)
        if local_snapshots:
            if args.snapshot_cache is None:
                snapshots = build_header_snapshots(tests, stage, directory, env, local_snapshots)
            else:
                import snapshot_cache

                snapshots = snapshot_cache.materialize(
                    args.snapshot_cache,
                    stage,
                    tests,
                    directory,
                    env,
                    local_snapshots,
                    lambda target, requested: build_header_snapshots(tests, stage, target, env, requested),
                )
            env.update(snapshots)
        if use_worker:
            return run_with_worker(command, tests, stage, directory, env)
        return subprocess.run(command, env=env).returncode


def main():
    args = parse_args()
    start = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    status = 1
    try:
        status = run(args)
    except subprocess.CalledProcessError as error:
        status = error.returncode
        print(f"lean_test: {error}", file=sys.stderr)
    except (OSError, ValueError, KeyError) as error:
        print(f"lean_test: {error}", file=sys.stderr)
    except KeyboardInterrupt:
        status = 130
    if args.metrics:
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        metrics = {
            "wall_seconds": time.monotonic() - start,
            "user_cpu_seconds": after.ru_utime - before.ru_utime,
            "system_cpu_seconds": after.ru_stime - before.ru_stime,
            "max_child_rss_kib": after.ru_maxrss / 1024 if sys.platform == "darwin" else after.ru_maxrss,
            "exit_code": status,
        }
        try:
            args.metrics.parent.mkdir(parents=True, exist_ok=True)
            args.metrics.write_text(json.dumps(metrics, indent=2) + "\n")
        except OSError as error:
            print(f"lean_test: {error}", file=sys.stderr)
            return 1
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    sys.exit(main())
