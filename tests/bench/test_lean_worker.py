"""Native worker integration tests. Set LEAN_WORKER_STAGE to a built Lean stage."""

import os
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


STAGE = os.environ.get("LEAN_WORKER_STAGE")
SETUP_TIMEOUT = 300
PROBE = """
def main (args : List String) : IO Unit := do
  IO.println s!"args={repr args}"
  IO.println s!"cwd={← IO.currentDir}"
  IO.println s!"client={(← IO.getEnv "LEAN_WORKER_TEST_CLIENT").getD "<unset>"}"
  IO.println s!"broker={(← IO.getEnv "LEAN_WORKER_TEST_BROKER").getD "<unset>"}"
  IO.eprintln "worker stderr"
  match args.head? with
  | some "mutate" => IO.Process.setCurrentDir ".."
  | some "exit" => IO.Process.exit 17
  | some "hold" =>
    IO.FS.writeFile "ready" (← IO.FS.realPath "/proc/self").toString
    for _ in [:1800] do
      if ← (System.FilePath.mk "release").pathExists then return
      IO.sleep 50
    throw (IO.userError "timed out waiting for release")
  | _ => pure ()
"""
LEAN_ARGS = ("-DstderrAsMessages=false", "--run", "probe.lean")


@unittest.skipUnless(sys.platform == "linux" and STAGE, "requires Linux and LEAN_WORKER_STAGE")
class NativeLeanWorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stage = Path(STAGE).resolve()
        temporary = tempfile.TemporaryDirectory(prefix="lean-worker-test-")
        cls.addClassCleanup(temporary.cleanup)
        cls.directory = Path(temporary.name).resolve()
        cls.worker = cls.directory / "lean_worker"
        source = Path(__file__).resolve().with_name("lean_worker.c")
        subprocess.run(
            ["cc", "-O2", "-Wall", "-Wextra", str(source), "-ldl", "-o", str(cls.worker)],
            check=True,
            timeout=SETUP_TIMEOUT,
        )

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(dir=self.directory))
        self.env = {**os.environ, "UV_USE_IO_URING": "0"}
        for key in ("LEAN_WORKER_TEST_CLIENT", "LEAN_WORKER_TEST_BROKER"):
            self.env.pop(key, None)
        broker_end, self.request_end = socket.socketpair(type=socket.SOCK_SEQPACKET)
        with broker_end:
            fd = broker_end.fileno()
            self.broker = subprocess.Popen(
                [str(self.worker), "--serve-fd", str(fd), str(self.stage)],
                cwd=self.directory,
                env={**self.env, "LEAN_WORKER_TEST_BROKER": "must not reach jobs"},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                pass_fds=(fd,),
            )
        self.addCleanup(self._stop, self.broker)
        self.addCleanup(self.request_end.close)
        self.assertTrue(
            select.select([self.broker.stderr], [], [], SETUP_TIMEOUT)[0], "worker did not get ready"
        )
        self.assertEqual(self.broker.stderr.readline(), b"ready\n")

    @staticmethod
    def _stop(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()

    def prepare(self, name):
        directory = self.directory / name
        directory.mkdir()
        (directory / "probe.lean").write_text(PROBE, encoding="utf-8")
        return directory

    def start_job(self, directory, *args, env=None, lean_args=LEAN_ARGS):
        fd = self.request_end.fileno()
        process = subprocess.Popen(
            [str(self.worker), "--client-fd", str(fd), *lean_args, *args],
            cwd=directory,
            env=self.env if env is None else env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(fd,),
        )
        self.addCleanup(self._stop, process)
        return process

    @staticmethod
    def finish(process):
        stdout, stderr = process.communicate(timeout=30)
        return process.returncode, stdout, stderr

    def wait_until(self, predicate, message):
        deadline = time.monotonic() + 20
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail(message)
            time.sleep(0.025)

    def wait_for_job(self, directory, client):
        ready = directory / "ready"

        def started():
            if client.poll() is not None:
                self.fail(f"job exited before reaching probe: {self.finish(client)!r}")
            return ready.is_file() and ready.stat().st_size

        self.wait_until(started, "job did not reach probe")
        return Path(ready.read_text())

    def test_worker_matches_stock_argv_cwd_environment_and_output(self):
        cases = (
            ("first path", ("mutate", "argument with spaces", "", "--dash", "λ"), "value with spaces"),
            ("second path", ("next",), None),
        )
        for name, args, value in cases:
            with self.subTest(name=name):
                directory = self.prepare(name)
                env = self.env if value is None else {**self.env, "LEAN_WORKER_TEST_CLIENT": value}
                stock = subprocess.run(
                    [str(self.stage / "bin/lean"), *LEAN_ARGS, *args],
                    cwd=directory, env=env, capture_output=True, timeout=SETUP_TIMEOUT,
                )
                result = self.finish(self.start_job(directory, *args, env=env))
                self.assertEqual(result, (stock.returncode, stock.stdout, stock.stderr))
                status, stdout, stderr = result
                self.assertEqual(status, 0, result)
                self.assertIn(f"cwd={directory}\n".encode(), stdout)
                self.assertIn(f"client={value or '<unset>'}\n".encode(), stdout)
                self.assertIn(b"broker=<unset>\n", stdout)
                self.assertEqual(stderr, b"worker stderr\n")

    def test_loads_header_snapshot_saved_by_stock_lean(self):
        lean = str(self.stage / "bin/lean")
        snapshot = self.directory / "init.snap"
        options = ("-DprintMessageEndPos=true", "-DElab.inServer=true")
        saved = subprocess.run(
            [lean, "--stdin", f"--incr-header-save={snapshot}", *options],
            input=b"", cwd=self.directory, env=self.env, capture_output=True, timeout=SETUP_TIMEOUT,
        )
        self.assertEqual(saved.returncode, 0, (saved.stdout, saved.stderr))
        self.assertTrue(snapshot.is_file())
        (self.directory / "snapshot_probe.lean").write_text(
            "#eval (List.range 5).map (· + 1)\n", encoding="utf-8",
        )
        args = (*options, f"--incr-load={snapshot}", "snapshot_probe.lean")
        stock = subprocess.run(
            [lean, *args], cwd=self.directory, env=self.env, capture_output=True, timeout=SETUP_TIMEOUT,
        )
        self.assertEqual(stock.returncode, 0, (stock.stdout, stock.stderr))
        self.assertIn(b"[1, 2, 3, 4, 5]", stock.stdout)
        result = self.finish(self.start_job(self.directory, lean_args=args))
        self.assertEqual(result, (stock.returncode, stock.stdout, stock.stderr))

    def test_jobs_overlap_with_distinct_working_directories(self):
        first = self.prepare("first")
        second = self.prepare("second")
        first_job = self.start_job(first, "hold")
        first_pid = self.wait_for_job(first, first_job)
        second_job = self.start_job(second, "hold")
        second_pid = self.wait_for_job(second, second_job)
        self.assertNotEqual(first_pid, second_pid)
        self.assertIsNone(first_job.poll())
        for directory, job in ((first, first_job), (second, second_job)):
            (directory / "release").touch()
            status, stdout, stderr = self.finish(job)
            self.assertEqual(status, 0, (stdout, stderr))
            self.assertIn(f"cwd={directory}\n".encode(), stdout)

    def test_disconnected_client_is_reaped_and_next_job_runs(self):
        directory = self.prepare("disconnect")
        client = self.start_job(directory, "hold")
        child = self.wait_for_job(directory, client)
        self.assertTrue(child.is_dir())
        client.kill()
        client.wait(timeout=10)
        self.wait_until(lambda: not child.exists(), "disconnect left the Lean job alive")

        status, stdout, stderr = self.finish(self.start_job(self.prepare("exit"), "exit"))
        self.assertEqual(status, 17, (stdout, stderr))
        self.assertEqual(stderr, b"worker stderr\n")
        self.request_end.close()
        self.assertEqual(self.broker.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
