"""Exercise persistent snapshot caching without invoking Lean."""

import json
import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from snapshot_cache import materialize


INIT = "LEAN_HEADER_SNAPSHOT_INIT"
LEAN = "LEAN_HEADER_SNAPSHOT_LEAN"


class SnapshotCacheTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.root = root
        self.stage = root / "stage"
        self.tests = root / "tests"
        self.cache = root / "cache"
        self.compiler = self.write("stage/bin/lean", b"executable")
        self.compiler.chmod(0o700)
        self.library = self.write("stage/lib/lean/libleanshared.so", b"library")
        self.dependency = self.write("stage/lib/lean/Init.olean", b"olean")
        self.util = self.write("tests/util.sh", b"utilities")
        self.builder = self.write("tests/build_lean_header_snapshots.sh", b"builder")
        self.calls = []

    def write(self, path, content):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def build(self, directory, requested):
        self.calls.append(tuple(requested))
        result = {}
        for key in requested:
            snapshot = directory / f"{key}.snap"
            snapshot.write_text(f"snapshot {key}")
            snapshot.with_suffix(".snap.deps").write_text(
                json.dumps([{"olean": str(self.dependency)}])
            )
            result[key] = str(snapshot)
        return result

    def run_cache(self, requested=(INIT,), *, build=None, env=None):
        directory = Path(tempfile.mkdtemp(dir=self.root))
        results = materialize(
            self.cache, self.stage, self.tests, directory, env or {},
            list(requested), build or self.build,
        )
        self.assertEqual(set(results), set(requested))
        for key, name in results.items():
            path = Path(name)
            self.assertTrue(path.is_relative_to(directory))
            self.assertEqual(path.read_text(), f"snapshot {key}")
            self.assertEqual(
                json.loads(path.with_suffix(".snap.deps").read_text()),
                [{"olean": str(self.dependency)}],
            )
        return {key: Path(name) for key, name in results.items()}

    def test_reuses_snapshots_in_private_run_directories(self):
        first = self.run_cache((INIT, LEAN))
        first[INIT].write_text("changed by caller")
        second = self.run_cache((INIT, LEAN))
        self.assertNotEqual(first[INIT], second[INIT])
        self.assertEqual(sorted(key for call in self.calls for key in call), sorted((INIT, LEAN)))
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o700)

    def test_invalidates_changed_inputs_with_restored_mtime(self):
        self.run_cache()
        for expected_calls, path in enumerate(
            (self.compiler, self.util, self.builder, self.library, self.dependency),
            start=2,
        ):
            with self.subTest(path=path.name):
                old = path.stat()
                path.write_bytes(b"x" * old.st_size)
                os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
                self.run_cache()
                self.assertEqual(len(self.calls), expected_calls)

    def test_corrupted_cache_entry_is_rebuilt(self):
        self.run_cache()
        (snapshot,) = self.cache.rglob("*.snap")
        before = snapshot.stat()
        snapshot.write_bytes(b"x" * before.st_size)
        os.utime(snapshot, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.run_cache()
        self.assertEqual(self.calls, [(INIT,), (INIT,)])
        self.run_cache()
        self.assertEqual(len(self.calls), 2)

    def test_corrupted_dependency_sidecar_is_rebuilt(self):
        self.run_cache()
        (sidecar,) = self.cache.rglob("*.snap.deps")
        # Keep the dependency records valid so this exercises sidecar integrity.
        sidecar.write_text(json.dumps(json.loads(sidecar.read_text()), separators=(",", ":")))
        self.run_cache()
        self.assertEqual(self.calls, [(INIT,), (INIT,)])

    def test_does_not_publish_if_dependency_changes_during_build(self):
        def changing_build(directory, requested):
            result = self.build(directory, requested)
            self.dependency.write_bytes(b"new olean")
            return result

        with self.assertRaisesRegex(ValueError, "stage dependency changed"):
            self.run_cache(build=changing_build)
        self.assertEqual(list(self.cache.rglob("*.snap")), [])
        self.run_cache()
        self.assertEqual(self.calls, [(INIT,), (INIT,)])

    def test_partial_hit_builds_only_the_missing_snapshot(self):
        self.run_cache((INIT,))
        self.calls.clear()
        self.run_cache((LEAN, INIT))
        self.assertEqual(self.calls, [(LEAN,)])

    def test_interrupted_build_does_not_publish(self):
        def incomplete(directory, requested):
            self.build(directory, requested[:1])
            raise RuntimeError("interrupted build")

        with self.assertRaisesRegex(RuntimeError, "interrupted build"):
            self.run_cache((INIT, LEAN), build=incomplete)
        self.assertEqual(list(self.cache.rglob("*.snap")), [])
        self.calls.clear()
        self.run_cache((INIT, LEAN))
        self.assertEqual(sorted(key for call in self.calls for key in call), sorted((INIT, LEAN)))

    def test_two_callers_share_one_build(self):
        start = threading.Barrier(2)
        build_entered = threading.Event()
        duplicate_build = threading.Event()
        resume_build = threading.Event()

        def build(directory, requested):
            if build_entered.is_set():
                duplicate_build.set()
            build_entered.set()
            if not resume_build.wait(timeout=5):
                raise TimeoutError("test did not release snapshot build")
            return self.build(directory, requested)

        def request():
            start.wait(timeout=5)
            return self.run_cache(build=build)[INIT]

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(request)
            second = pool.submit(request)
            try:
                self.assertTrue(build_entered.wait(timeout=5))
                self.assertFalse(duplicate_build.wait(timeout=0.1))
            finally:
                resume_build.set()
            self.assertNotEqual(first.result(timeout=5), second.result(timeout=5))
        self.assertEqual(self.calls, [(INIT,)])

    def test_custom_lean_path_bypasses_persistent_cache(self):
        self.run_cache()
        for _ in range(2):
            self.run_cache(env={"LEAN_PATH": str(self.root / "custom")})
        self.run_cache()
        self.assertEqual(self.calls, [(INIT,), (INIT,), (INIT,)])

    def test_rejects_public_cache_directory(self):
        self.cache.mkdir()
        self.cache.chmod(0o777)
        with self.assertRaises((OSError, ValueError)):
            self.run_cache()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
