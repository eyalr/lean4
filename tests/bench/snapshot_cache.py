"""Persistent cache for locally built Lean header snapshots."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from typing import Callable


_KEYS = {
    "LEAN_HEADER_SNAPSHOT_INIT": "init",
    "LEAN_HEADER_SNAPSHOT_LEAN": "lean",
}


def _log(message):
    print(f"snapshot cache: {message}", file=sys.stderr)


def _stat_fields(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _fingerprint(path):
    target = path.resolve(strict=True)
    link = path.lstat()
    mark = [str(target), *_stat_fields(link)]
    if stat.S_ISLNK(link.st_mode):
        mark.extend(_stat_fields(target.stat()))
    return mark


def _identity(stage, tests):
    lib = stage / "lib/lean"
    paths = [stage / "bin/lean", tests / "util.sh", tests / "build_lean_header_snapshots.sh"]
    for folder in (stage / "lib", lib):
        paths.extend(
            file for file in folder.iterdir()
            if (file.name.endswith(".so") or ".so." in file.name) and file.is_file()
        )
    roots = (stage / "bin", stage / "lib", lib)
    paths.extend(path for path in roots if path.is_symlink())
    return {"stage": str(stage), "lib": str(lib.resolve(strict=True)),
            "files": {str(path): _fingerprint(path) for path in paths}}


def _dependencies(sidecar, roots):
    entries = json.loads(sidecar.read_text())
    if not isinstance(entries, list) or not entries:
        raise ValueError("invalid dependency list")
    lib, real_lib = roots
    dependencies = {}
    for entry in entries:
        if not isinstance(entry, dict) or not entry:
            raise ValueError("invalid module dependency record")
        for name in entry.values():
            if not isinstance(name, str) or not name.startswith("/") or ".." in name.split("/"):
                raise ValueError("invalid module dependency path")
            path = os.path.normpath(name)
            if path.startswith(lib):
                canonical = real_lib + path[len(lib):]
            elif path.startswith(real_lib):
                canonical = path
            else:
                raise ValueError("dependency outside stage library")
            info = os.stat(name)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("dependency is not a regular file")
            dependencies[canonical] = _stat_fields(info)
    return dependencies


def _inventory(real_lib):
    # The set is unknown before building, so record candidate file metadata.
    endings = (".olean", ".olean.private", ".olean.server", ".ir", ".ir.sig", ".ilean")
    inventory = {}
    for directory, _, files in os.walk(real_lib):
        for name in files:
            if not name.endswith(endings):
                continue
            path = os.path.join(directory, name)
            info = os.stat(path)
            if stat.S_ISREG(info.st_mode):
                inventory[path] = _stat_fields(info)
    return inventory


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _deps(path):
    return path.with_name(path.name + ".deps")


def _meta(path):
    return path.with_name(path.name + ".json")


def _regular(path):
    return path.is_file() and not path.is_symlink()


def _restore(entry, destination, identity, roots):
    if not all(_regular(path) for path in (entry, _deps(entry), _meta(entry))):
        raise ValueError("missing cache files")
    meta = json.loads(_meta(entry).read_text())
    if not isinstance(meta, dict) or meta.get("version") != 2:
        raise ValueError("cache format changed")
    if meta.get("identity") != identity:
        raise ValueError("stage, compiler, shared library, or helper changed")
    dependencies = _dependencies(_deps(entry), roots)
    if meta.get("dependencies") != dependencies:
        raise ValueError("stage dependency changed")
    for source, target, key in (
        (entry, destination, "snapshot_sha256"),
        (_deps(entry), _deps(destination), "deps_sha256"),
    ):
        with source.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if _digest(target) != meta.get(key):
            raise ValueError("checksum mismatch")
    return dependencies


def _publish(entry, snapshot, identity, dependencies):
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=entry.parent) as work:
        staged = Path(work) / entry.name
        shutil.copyfile(snapshot, staged)
        shutil.copyfile(_deps(snapshot), _deps(staged))
        _meta(staged).write_text(json.dumps({
            "version": 2,
            "identity": identity,
            "dependencies": dependencies,
            "snapshot_sha256": _digest(staged),
            "deps_sha256": _digest(_deps(staged)),
        }))
        os.replace(staged, entry)
        os.replace(_deps(staged), _deps(entry))
        os.replace(_meta(staged), _meta(entry))


def _build_private(build, directory, requested):
    built = build(directory, requested)
    for key in requested:
        snapshot = Path(built[key])
        if (not snapshot.is_absolute() or not snapshot.resolve().is_relative_to(directory)
                or not _regular(snapshot)):
            raise ValueError(f"builder returned a snapshot outside the run directory: {snapshot}")
    return {key: str(built[key]) for key in requested}


def materialize(
    cache: Path,
    stage: Path,
    tests: Path,
    directory: Path,
    env: dict,
    requested: list[str],
    build: Callable[[Path, list[str]], dict[str, str]],
) -> dict[str, str]:
    """Copy valid cache entries into directory and build the requested misses."""
    if not requested:
        return {}
    if len(set(requested)) != len(requested) or any(key not in _KEYS for key in requested):
        raise ValueError("invalid header snapshot request")
    if sys.platform != "linux":
        raise ValueError("persistent header snapshot caching requires Linux")

    directory = directory.resolve()
    cache = cache.absolute()
    cache.mkdir(mode=0o700, exist_ok=True)
    info = cache.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.getuid():
        raise ValueError(f"snapshot cache must be a user-owned directory with mode 0700: {cache}")
    overrides = sorted(name for name, value in env.items() if value and (
        name in {"LEAN_PATH", "LEAN_SRC_PATH", "LEAN_SYSROOT", "LEAN_HEADER_SNAPSHOT_BIN",
                 "GLIBC_TUNABLES"}
        or name.startswith(("LD_", "DYLD_", "MALLOC_", "ASAN_", "LSAN_", "MSAN_", "TSAN_", "UBSAN_"))
    ))
    if overrides:
        _log("bypass with custom environment: " + ", ".join(overrides))
        return _build_private(build, directory, requested)

    import fcntl

    stage, tests = stage.absolute(), tests.absolute()
    lib = stage / "lib/lean"
    scope = hashlib.sha256(os.fsencode(str(stage)) + b"\0" + os.fsencode(str(tests))).hexdigest()
    lock = os.open(cache / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "rb") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        identity = _identity(stage, tests)
        real_lib = identity["lib"]
        roots = (str(lib) + "/", real_lib + "/")
        result = {}
        missing = []
        dependencies = {}
        entries = {key: cache / f"{scope}-{_KEYS[key]}.snap" for key in requested}
        for key, entry in entries.items():
            copy_dir = Path(tempfile.mkdtemp(prefix=f"cached-{_KEYS[key]}-", dir=directory))
            target = copy_dir / entry.name
            try:
                dependencies[key] = _restore(entry, target, identity, roots)
            except (OSError, ValueError) as error:
                shutil.rmtree(copy_dir)
                _log(f"miss {_KEYS[key]} ({error})")
                missing.append(key)
            else:
                _log(f"hit {_KEYS[key]}")
                result[key] = str(target)

        if missing:
            before = _inventory(real_lib)
            result.update(_build_private(build, directory, missing))
            for key in missing:
                snapshot = Path(result[key])
                try:
                    if not _regular(_deps(snapshot)):
                        raise ValueError("missing dependency sidecar")
                    observed = _dependencies(_deps(snapshot), roots)
                except ValueError as error:
                    _log(f"not stored {_KEYS[key]} ({error})")
                    continue
                for path, mark in observed.items():
                    if before.get(path) != mark:
                        raise ValueError(f"stage dependency changed while building snapshot: {path}")
                dependencies[key] = observed

        if _identity(stage, tests) != identity:
            raise ValueError("stage or snapshot helper changed during cache use")
        for key, observed in dependencies.items():
            if _dependencies(_deps(Path(result[key])), roots) != observed:
                raise ValueError("stage dependency changed during cache use")
        for key in missing:
            if key in dependencies:
                _publish(entries[key], Path(result[key]), identity, dependencies[key])

        return result
