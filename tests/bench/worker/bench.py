#!/usr/bin/env python3
"""Benchmark a configured Lean test suite using CTest's native scheduler."""

import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET


SNAPSHOT_VARS = ("LEAN_HEADER_SNAPSHOT_LEAN", "LEAN_HEADER_SNAPSHOT_INIT")


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="configured CTest build directory")
    parser.add_argument("label", help="filename prefix for this run")
    parser.add_argument("jobs", type=positive_int, help="CTest parallel job count")
    parser.add_argument("output", type=Path, help="directory for log, JUnit, and JSON results")
    parser.add_argument("--ctest", default="ctest", help="CTest executable")
    parser.add_argument("--workers", type=positive_int, help="number of persistent Lean workers")
    parser.add_argument("--lean", type=Path, help="worker executable input (default: STAGE/bin/lean)")
    parser.add_argument("--snapshots", action="store_true", help="build and reuse fresh header snapshots")
    parser.add_argument("--source", type=Path, help="Lean source checkout for snapshot setup")
    parser.add_argument("--seed-junit", type=Path, help="prior CTest JUnit report to seed an absent cost file")
    parser.add_argument("--reference", type=Path, help="CTest JUnit report to compare exactly by name and outcome")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", args.label):
        parser.error("label must be a filename prefix using letters, digits, dots, underscores, or hyphens")
    return args


def read_junit(path):
    cases = ET.parse(path).getroot().findall(".//testcase")
    if not cases:
        raise ValueError(f"no test cases in {path}")
    return cases


def outcome_counts(cases):
    return Counter(
        (
            case.attrib["name"],
            case.attrib.get("status", ""),
            tuple(sorted(child.tag for child in case if child.tag in ("failure", "error", "skipped"))),
        )
        for case in cases
    )


def outcome_diff(expected, actual):
    return {
        "missing": sorted((name, status, tags, count) for (name, status, tags), count in (expected - actual).items()),
        "unexpected": sorted((name, status, tags, count) for (name, status, tags), count in (actual - expected).items()),
    }


def seed_cost_data(stage, prior_junit):
    path = stage / "Testing" / "Temporary" / "CTestCostData.txt"
    if path.exists():
        return False
    costs = {}
    for case in read_junit(prior_junit):
        name = case.attrib["name"]
        if name == "---" or "\n" in name or "\r" in name:
            raise ValueError(f"test name cannot be represented in CTest cost data: {name!r}")
        if case.get("status") != "run" or case.find("failure") is not None or case.find("error") is not None:
            continue
        duration = float(case.attrib["time"])
        if not math.isfinite(duration) or duration < 0:
            raise ValueError(f"invalid JUnit duration for {name!r}")
        costs[name] = max(duration, costs.get(name, 0))
    if not costs:
        raise ValueError(f"no passing test durations in {prior_junit}")
    rows = sorted(costs.items(), key=lambda entry: (-entry[1], entry[0]))
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x") as cost_file:
            cost_file.writelines(f"{name} 1 {duration}\n" for name, duration in rows)
            cost_file.write("---\n")
    except FileExistsError:
        return False
    return True


def cmake_cache(stage):
    path = stage / "CMakeCache.txt"
    if not path.is_file():
        return {}
    entries = {}
    for line in path.read_text().splitlines():
        if match := re.fullmatch(r"([\w]+):\w+=(.*)", line):
            entries[match[1]] = match[2]
    return entries


def snapshot_scripts(cache, source):
    if source is None:
        home = cache.get("CMAKE_HOME_DIRECTORY")
        if home is None:
            raise ValueError("--snapshots requires --source or a stage CMakeCache.txt")
        source = Path(home)
        if source.name == "src":
            source = source.parent
    tests = source.resolve() / "tests"
    scripts = (tests / "with_stage1_test_env.sh", tests / "build_lean_header_snapshots.sh")
    for script in scripts:
        if not script.is_file():
            raise ValueError(f"missing snapshot setup script: {script}")
    return scripts


def measure(command, scripts, log, env):
    start = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    snapshot_exit = None
    ctest_exit = None
    if scripts:
        with tempfile.TemporaryDirectory(prefix="lean-header-snapshots-") as directory:
            for variable in SNAPSHOT_VARS:
                env[variable] = str(Path(directory) / f"{variable}.snap")
            snapshot_exit = subprocess.run(
                ["bash", *scripts], env=env, stdout=log, stderr=subprocess.STDOUT
            ).returncode
            if snapshot_exit == 0 and not all(Path(env[key]).is_file() for key in SNAPSHOT_VARS):
                log.write("Snapshot setup did not produce both requested files.\n")
                snapshot_exit = 1
            if snapshot_exit == 0:
                ctest_exit = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    else:
        ctest_exit = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {
        "wall_seconds": time.monotonic() - start,
        "user_cpu_seconds": after.ru_utime - before.ru_utime,
        "system_cpu_seconds": after.ru_stime - before.ru_stime,
        "max_child_rss_kib": after.ru_maxrss / 1024 if sys.platform == "darwin" else after.ru_maxrss,
        "snapshot_exit": snapshot_exit,
        "ctest_exit": ctest_exit,
    }


def main():
    args = parse_args()
    stage = args.stage.resolve()
    if not (stage / "CTestTestfile.cmake").is_file():
        raise ValueError(f"missing CTestTestfile.cmake in {stage}")
    cache = cmake_cache(stage)
    if cache.get("LEAN_HEADER_SNAPSHOTS", "OFF").upper() in {"ON", "TRUE", "YES", "Y", "1"}:
        raise ValueError("configure the benchmark stage with LEAN_HEADER_SNAPSHOTS=OFF")
    output = args.output.resolve()
    prefix = output / args.label
    log_path = prefix.with_name(f"{prefix.name}.log")
    junit_path = prefix.with_name(f"{prefix.name}.xml")
    metrics_path = prefix.with_name(f"{prefix.name}.json")
    for path in (log_path, junit_path, metrics_path):
        if path.exists():
            raise ValueError(f"output already exists: {path}")

    expected = outcome_counts(read_junit(args.reference)) if args.reference else None
    scripts = snapshot_scripts(cache, args.source) if args.snapshots else None
    command = [
        args.ctest, "--test-dir", str(stage), "--parallel", str(args.jobs),
        "--output-on-failure", "--output-junit", str(junit_path), "--no-tests=error",
    ]
    if args.workers:
        lean = (args.lean or stage / "bin" / "lean").absolute()
        if not os.access(lean, os.X_OK) or not lean.is_file():
            raise ValueError(f"Lean executable unavailable: {lean}")
        command = [
            "python3", str(Path(__file__).with_name("lean_workers.py").resolve()),
            "--lean", str(lean), "--workers", str(args.workers), "--", *command,
        ]

    seeded = seed_cost_data(stage, args.seed_junit) if args.seed_junit else False
    env = {key: value for key, value in os.environ.items() if key not in SNAPSHOT_VARS}
    output.mkdir(parents=True, exist_ok=True)
    with log_path.open("x") as log:
        metrics = measure(command, scripts, log, env)
    metrics.update(
        label=args.label,
        stage=str(stage),
        jobs=args.jobs,
        workers=args.workers,
        snapshots=args.snapshots,
        seeded_cost_data=seeded,
    )
    error = None
    try:
        actual = outcome_counts(read_junit(junit_path))
        metrics["test_count"] = actual.total()
        if expected is not None:
            diff = outcome_diff(expected, actual)
            metrics["reference_diff"] = diff
            if diff["missing"] or diff["unexpected"]:
                error = f"JUnit differs from {args.reference}; see {metrics_path}"
    except (OSError, ValueError, ET.ParseError) as exc:
        error = f"JUnit result unavailable: {exc}"
    if error:
        metrics["error"] = error
    metrics_path.write_text(json.dumps(metrics, indent=2) + "\n")
    print(metrics_path)
    if error:
        print(error, file=sys.stderr)
    if metrics["snapshot_exit"] not in (None, 0):
        print(f"Snapshot setup exited with status {metrics['snapshot_exit']}; see {log_path}", file=sys.stderr)
    elif metrics["ctest_exit"] not in (None, 0):
        print(f"CTest command exited with status {metrics['ctest_exit']}; see {log_path}", file=sys.stderr)
    return int(metrics["ctest_exit"] != 0 or error is not None)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        sys.exit(str(error))
