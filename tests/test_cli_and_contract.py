# -*- coding: utf-8 -*-
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest

from csi_restore.cli import main
from csi_restore.loader import load_input_file
from csi_restore import Reconciler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CliTests(unittest.TestCase):
    def test_demo_incident_prints_json_report(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            exit_code = main(["--demo", "--scenario", "incident-stale-link"])
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["state"], "failed")
        self.assertIn("E_VOLUME_STALE_CONTENT_ASSOCIATION", payload["error_map"])
        # Non-healthy report exits 0 unless --strict is used (reporter mode).
        self.assertEqual(exit_code, 0)

    def test_demo_healthy_strict_exits_zero(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            exit_code = main(["--demo", "--scenario", "healthy-cross-namespace",
                              "--strict"])
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["state"], "completed")
        self.assertEqual(exit_code, 0)

    def test_demo_incident_strict_exits_one(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            exit_code = main(["--demo", "--scenario", "incident-stale-link",
                              "--strict"])
        self.assertEqual(exit_code, 1)

    def test_module_entrypoint_runs(self):
        proc = subprocess.run(
            [sys.executable, "-m", "csi_restore", "--demo",
             "--scenario", "healthy-expansion"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["state"], "completed")

    def test_example_fixture_file_reconciles(self):
        fixture = os.path.join(ROOT, "examples", "incident.json")
        if not os.path.exists(fixture):
            self.skipTest("examples/incident.json not generated yet")
        restore_input = load_input_file(fixture)
        report = Reconciler().reconcile(restore_input)
        self.assertEqual(report.state, "failed")
        self.assertIn("E_VOLUME_STALE_CONTENT_ASSOCIATION", report.error_map)


class ReadmeContractTests(unittest.TestCase):
    def test_readme_documents_offline_no_kubernetes(self):
        readme_path = os.path.join(ROOT, "README.md")
        with open(readme_path, "r", encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("不连接 Kubernetes", text)
        self.assertIn("python -m unittest", text)
        self.assertIn("Python 3.8", text)
        for keyword in ("VolumeSnapshot", "VolumeSnapshotContent", "PVC", "PV",
                        "MountEvent", "跨命名空间", "容量", "回滚"):
            self.assertIn(keyword, text, "README missing keyword %s" % keyword)


if __name__ == "__main__":
    unittest.main()
