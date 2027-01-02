import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "kit/scripts/wikidebia_deployment_mailbox_reconcile.py"
spec = importlib.util.spec_from_file_location("mailbox_reconcile", SCRIPT)
reconcile = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(reconcile)


class MailboxReconcileTests(unittest.TestCase):
	def setUp(self):
		self.temp = tempfile.TemporaryDirectory()
		self.addCleanup(self.temp.cleanup)
		self.root = Path(self.temp.name)
		self.mailbox = self.root / "mailbox"
		self.mailbox.mkdir(mode=0o700)
		self.worker = self.mailbox / "deployment-mailbox.py"
		self.worker.write_text("--reconcile-blocked\nreconcile_blocked\n")
		self.worker.chmod(0o600)
		self.status = self.mailbox / "status.json"
		self.request = "a" * 40
		self.status.write_text(json.dumps({
			"schema": 1,
			"state": "blocked",
			"reason": "updater_not_complete",
			"request_sha": self.request,
		}) + "\n")
		self.status.chmod(0o600)
		self.farm = self.root / "farm"
		self.core = self.farm / "extensions/Wikidebates"
		self.core.mkdir(parents=True)
		self.pending = self.root / "pending.json"

	def patches(self):
		return (
			patch.object(reconcile, "MAILBOX", self.mailbox),
			patch.object(reconcile, "WORKER", self.worker),
			patch.object(reconcile, "STATUS", self.status),
			patch.object(reconcile, "FARM", self.farm),
			patch.object(reconcile, "CORE", self.core),
			patch.object(reconcile, "PENDING", self.pending),
			patch.object(reconcile.pwd, "getpwuid",
				return_value=types.SimpleNamespace(pw_name="webmaster")),
			patch.object(reconcile, "git_head",
				side_effect=["b" * 40, "c" * 40]),
		)

	def test_reconcile_uses_only_fixed_worker_mode_and_observed_revisions(self):
		def run(argv, **kwargs):
			self.assertEqual(argv, [
				"/usr/bin/python3", "-B", str(self.worker), "--reconcile-blocked",
				self.request, "b" * 40, "c" * 40,
			])
			self.assertEqual(kwargs["cwd"], self.farm)
			self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
			self.assertFalse(kwargs["check"])
			return subprocess.CompletedProcess(argv, 0,
				stdout="DEPLOY_MAILBOX_RECONCILED=PASS\n")

		with self.patches()[0], self.patches()[1], self.patches()[2], self.patches()[3], \
				self.patches()[4], self.patches()[5], self.patches()[6], self.patches()[7], \
				patch.object(reconcile.subprocess, "run", side_effect=run):
			self.assertEqual(reconcile.main(["--project-root", str(Path.cwd())]), 0)

	def test_refuses_any_nonterminal_receipt_before_invoking_worker(self):
		self.status.write_text(json.dumps({
			"schema": 1,
			"state": "blocked",
			"reason": "operation_failed",
			"request_sha": self.request,
		}) + "\n")
		self.status.chmod(0o600)
		with self.patches()[0], self.patches()[1], self.patches()[2], self.patches()[3], \
				self.patches()[4], self.patches()[5], self.patches()[6], self.patches()[7], \
				patch.object(reconcile.subprocess, "run") as run:
			with self.assertRaisesRegex(reconcile.ReconcileError,
					"Aucun échec terminal réconciliable"):
				reconcile.main(["--project-root", str(Path.cwd())])
			run.assert_not_called()

	def test_exact_ci_incident_requires_pinned_worker_and_request(self):
		body=self.worker.read_bytes()
		blob=hashlib.sha1(b"blob "+str(len(body)).encode("ascii")+b"\0"+body).hexdigest()
		value={"schema":1,"state":"blocked","reason":"ci_required_not_green",
			"request_sha":reconcile.CI_INCIDENT_REQUEST}
		self.status.write_text(json.dumps(value))
		with self.patches()[0], self.patches()[1], self.patches()[2], self.patches()[3], \
				self.patches()[4], self.patches()[5], self.patches()[6], self.patches()[7], \
				patch.object(reconcile.subprocess, "run") as run:
			with self.assertRaises(reconcile.ReconcileError):
				reconcile.main(["--project-root", str(Path.cwd())])
			run.assert_not_called()
			with patch.object(reconcile, "CI_WORKER_BLOB", blob):
				value["request_sha"]=self.request
				self.status.write_text(json.dumps(value))
				with self.assertRaises(reconcile.ReconcileError):
					reconcile.main(["--project-root", str(Path.cwd())])
				run.assert_not_called()
				value["request_sha"]=reconcile.CI_INCIDENT_REQUEST
				self.status.write_text(json.dumps(value))
				run.return_value=subprocess.CompletedProcess([],0,stdout="DEPLOY_MAILBOX_CI_RECONCILED=PASS\n")
				self.assertEqual(reconcile.main(["--project-root", str(Path.cwd())]),0)
				self.assertEqual(run.call_args.args[0],["/usr/bin/python3","-B",str(self.worker),
					"--reconcile-ci-incident",value["request_sha"],"b"*40,"c"*40])

	def test_parser_accepts_no_client_controlled_deployment_argument(self):
		parser = reconcile.build_parser()
		self.assertEqual(parser.parse_args(["--project-root", str(Path.cwd())]).project_root,
			Path.cwd())
		with self.assertRaises(SystemExit):
			parser.parse_args(["unexpected"])


if __name__ == "__main__":
	unittest.main()
