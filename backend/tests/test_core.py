"""Tests for the runner and job queue (stdlib only; uses tests/fake_myth.py)."""
import asyncio
import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.config import load_settings  # noqa: E402
from app.jobs import JobManager, JobStatus, QueueFullError  # noqa: E402
from app.runner import (  # noqa: E402
    AnalysisOptions, ProcessResult, build_command, parse_mythril_output, run_process,
)

FAKE = os.path.join(ROOT, "tests", "fake_myth.py")
os.chmod(FAKE, os.stat(FAKE).st_mode | stat.S_IXUSR)


class BuildCommandTests(unittest.TestCase):
    def test_source(self):
        o = AnalysisOptions(tx_count=3, execution_timeout=60, solc_version="0.8.20",
                            contract_name="Vault", modules=["SuicideModule"])
        cmd = build_command("myth", "source", "/w/contract.sol", o)
        self.assertEqual(cmd[:3], ["myth", "analyze", "/w/contract.sol:Vault"])
        for pair in (["--solv", "0.8.20"], ["-o", "text"], ["-t", "3"],
                     ["--execution-timeout", "60"], ["-m", "SuicideModule"]):
            i = cmd.index(pair[0])
            self.assertEqual(cmd[i + 1], pair[1])

    def test_bytecode(self):
        cmd = build_command("myth", "bytecode", "/w/b.hex", AnalysisOptions(), bin_runtime=True)
        self.assertIn("-f", cmd)
        self.assertIn("--bin-runtime", cmd)
        self.assertNotIn("--solv", cmd)

    def test_rejects_injection(self):
        for bad in (AnalysisOptions(solc_version="0.8.20; rm -rf /"),
                    AnalysisOptions(contract_name="A --rpc evil"),
                    AnalysisOptions(modules=["--rpc"])):
            with self.assertRaises(ValueError):
                build_command("myth", "source", "/w/c.sol", bad)


class ParseTests(unittest.TestCase):
    def test_timeout(self):
        r = parse_mythril_output(ProcessResult(None, "", "", True, 5.0))
        self.assertFalse(r["success"])
        self.assertIn("time limit", r["error"])

    def test_output_unchanged_except_server_paths(self):
        out = "  ==== X ====\nerror in /tmp/job-x/contract.sol\n\n"
        r = parse_mythril_output(ProcessResult(1, out, "", False, 1), "/tmp/job-x")
        self.assertTrue(r["success"])
        self.assertEqual(r["raw_output"], "  ==== X ====\nerror in contract.sol\n\n")


class RunnerAndQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        self.settings = load_settings(myth_bin=FAKE, work_dir=self.tmp, max_concurrent_jobs=2,
                                      max_queue_size=3, hard_kill_grace=1)
        self.mgr = JobManager(self.settings)
        await self.mgr.start()

    async def asyncTearDown(self):
        await self.mgr.stop()

    async def _wait(self, job, timeout=20):
        await asyncio.wait_for(job.done.wait(), timeout)
        return job

    def _opts(self, **kw):
        base = dict(tx_count=2, execution_timeout=1, create_timeout=1)
        base.update(kw)
        return AnalysisOptions(**base)

    async def test_source_raw_output(self):
        job = self.mgr.submit("source", b"contract Vault {}", self._opts(execution_timeout=30))
        await self._wait(job)
        self.assertEqual(job.status, JobStatus.COMPLETED, job.error)
        # Exactly what Mythril printed, stderr in order, no server path.
        self.assertEqual(
            job.result["raw_output"],
            "==== Unprotected Selfdestruct ====\nSWC ID: 106\nSeverity: High\n"
            "mythril.laser: a log line\n"
            "--------------------\nIn file: contract.sol:22\n\nselfdestruct(payable(msg.sender))\n",
        )
        self.assertEqual(job.result["mythril_exit_code"], 1)
        self.assertNotIn("issues", job.result)
        self.assertFalse(os.path.exists(job.workdir))               # cleaned up

    async def test_bytecode(self):
        job = self.mgr.submit("bytecode", b"6080604052", self._opts(execution_timeout=30))
        await self._wait(job)
        self.assertEqual(job.status, JobStatus.COMPLETED)

    async def test_mythril_reported_error_is_its_output(self):
        job = self.mgr.submit("source", b"SOLCERR", self._opts(execution_timeout=30))
        await self._wait(job)
        self.assertEqual(job.status, JobStatus.COMPLETED)
        self.assertIsNone(job.error)
        self.assertEqual(job.result["raw_output"],
                         "mythril.interfaces.cli [ERROR]: Solc experienced a fatal error.\n\n"
                         "contract.sol:1:1: ParserError\n")

    async def test_hard_timeout_kills(self):
        # hard limit = 1 + 1 + 1 = 3s; fake myth sleeps 60s
        job = self.mgr.submit("source", b"SLEEP", self._opts())
        await self._wait(job, timeout=15)
        self.assertEqual(job.status, JobStatus.FAILED)
        self.assertIn("time limit", job.error)
        self.assertEqual(job.result["raw_output"], "")

    async def test_cancel_running(self):
        job = self.mgr.submit("source", b"SLEEP", self._opts(execution_timeout=100))
        for _ in range(50):
            if job.status == JobStatus.RUNNING and job._task is not None:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)  # let the subprocess actually start
        self.mgr.cancel(job.id)
        await self._wait(job, timeout=5)
        self.assertEqual(job.status, JobStatus.CANCELLED)

    async def test_queue_full(self):
        # 2 workers busy + queue of 3 -> the 6th submit must be rejected
        jobs = [self.mgr.submit("source", b"SLEEP", self._opts(execution_timeout=100))
                for _ in range(2)]
        await asyncio.sleep(0.3)
        jobs += [self.mgr.submit("source", b"SLEEP", self._opts(execution_timeout=100))
                 for _ in range(3)]
        with self.assertRaises(QueueFullError):
            self.mgr.submit("source", b"SLEEP", self._opts())
        for j in jobs:
            self.mgr.cancel(j.id)

    async def test_run_process_no_shell(self):
        r = await run_process(["/bin/echo", "$(id)", ";", "ls"], self.tmp, 5)
        self.assertEqual(r.stdout.strip(), "$(id) ; ls")


if __name__ == "__main__":
    unittest.main(verbosity=2)
