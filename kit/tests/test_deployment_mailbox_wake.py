from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/wikidebia_deployment_mailbox_wake.py"
SPEC = importlib.util.spec_from_file_location("deployment_mailbox_wake", SCRIPT)
wake = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wake)


def blob(body):
	return hashlib.sha1(b"blob " + str(len(body)).encode("ascii") + b"\0" + body).hexdigest()


class DeploymentMailboxWakeTests(unittest.TestCase):
	def setUp(self):
		self.temporary = tempfile.TemporaryDirectory()
		self.root = Path(self.temporary.name) / "mailbox"
		self.root.mkdir(mode=0o700)
		self.worker = self.root / "deployment-mailbox.py"
		self.schedule = self.root / "schedule.py"
		self.worker.write_bytes(b"worker\n")
		self.schedule.write_bytes(b"schedule\n")
		self.worker.chmod(0o600)
		self.schedule.chmod(0o600)
		self.patches = [
			patch.object(wake, "ROOT", self.root),
			patch.object(wake, "WORKER", self.worker),
			patch.object(wake, "SCHEDULE", self.schedule),
			patch.object(wake, "EXPECTED_BLOBS", {
				self.worker.name: blob(self.worker.read_bytes()),
				self.schedule.name: blob(self.schedule.read_bytes()),
			}),
			patch.object(wake, "LIMITS", {
				self.worker.name: 1024,
				self.schedule.name: 1024,
			}),
		]
		for item in self.patches:
			item.start()

	def tearDown(self):
		for item in reversed(self.patches):
			item.stop()
		self.temporary.cleanup()

	def test_exact_git_blob_identity_and_modes(self):
		wake._verify_installed_scripts()
		self.worker.write_bytes(b"changed\n")
		with self.assertRaisesRegex(wake.DeploymentMailboxWakeError,
				"deployment_mailbox_script_identity"):
			wake._verify_installed_scripts()

	def test_main_uses_only_fixed_scheduler_and_worker_argv(self):
		calls = []
		def run(argv, timeout=None):
			calls.append((argv, timeout))
			if argv[-1] == "install":
				return "DEPLOY_MAILBOX_CRON=ENABLED\nOTHER_CRON_ENTRIES_UNCHANGED=yes\n"
			return ""
		uid = os.geteuid()
		with patch.object(wake.os, "geteuid", return_value=uid), \
				patch.object(wake.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="webmaster")), \
				patch.object(wake, "_run", side_effect=run):
			self.assertEqual(wake.main(["--project-root", str(Path(self.temporary.name))]), 0)
		self.assertEqual(calls, [
			(["/usr/bin/python3", "-B", str(self.schedule), "install"], 15),
			(["/usr/bin/python3", "-B", str(self.worker)], None),
		])

	def test_main_refuses_wrong_account_before_execution(self):
		with patch.object(wake.os, "geteuid", return_value=0), \
				patch.object(wake, "_run") as run:
			self.assertEqual(wake.main(["--project-root", str(Path(self.temporary.name))]), 1)
			run.assert_not_called()


if __name__ == "__main__":
	unittest.main()
