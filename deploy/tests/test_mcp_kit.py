"""Offline contract tests for the existing kit/MCP boundary."""
import argparse
import base64
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
	"mcp_kit", Path(__file__).resolve().parents[1] / "mcp_kit.py")
mcp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp)


class McpKitTests(unittest.TestCase):
	def setUp(self):
		temporary = tempfile.TemporaryDirectory()
		self.addCleanup(temporary.cleanup)
		self.root = Path(temporary.name).resolve()
		(self.root / ".git").mkdir()
		(self.root / "incoming").mkdir()
		(self.root / "private").mkdir()
		(self.root / "private/user-password.cfg").write_text("private sentinel")
		self.parser = argparse.ArgumentParser()
		self.parser.add_argument("--root", type=Path)
		sub = self.parser.add_subparsers(dest="command", required=True)
		sub.add_parser("doctor").add_argument("--check-auth", action="store_true")
		graph = sub.add_parser("graph-extract")
		graph.add_argument("debate_title")
		graph.add_argument("--output-dir", type=Path)
		graph.add_argument("--family", default="wikidebates")
		graph.add_argument("--lang", default="fr")
		graph.add_argument("--slug")
		sub.add_parser("creation-prepare").add_argument("--plan")
		sub.add_parser("corpus-init-from-snapshot").add_argument("--skip-validation", action="store_true")
		sub.add_parser("upgrade")
		sub.add_parser("unreviewed-command")

	def handle(self, request):
		return mcp.handle(self.root, self.parser, request)

	def test_generic_scope_and_catalog(self):
		catalog = self.handle({"operation": "catalog"})
		self.assertEqual(catalog["scope"], "wikidebates:wikidebia:operate")
		self.assertIn("doctor", catalog["commands"])
		self.assertNotIn("upgrade", catalog["commands"])
		self.assertNotIn("unreviewed-command", catalog["commands"])
		self.assertIn("--check-auth", self.handle(
			{"operation": "command.help", "command": "doctor"})["help"])

	def test_private_lock_environment_is_consumed_and_validated(self):
		with patch.dict(os.environ, {"WIKIDEBIA_MCP_PROJECT_LOCK_FD": "17"}):
			self.assertEqual(mcp.inherited_lock_option(None), 17)
			self.assertNotIn("WIKIDEBIA_MCP_PROJECT_LOCK_FD", os.environ)
		with patch.dict(os.environ, {"WIKIDEBIA_MCP_PROJECT_LOCK_FD": "17"}):
			with self.assertRaises(mcp.AdapterError):
				mcp.inherited_lock_option(18)
		with patch.dict(os.environ, {"WIKIDEBIA_MCP_PROJECT_LOCK_FD": "invalid"}):
			with self.assertRaises(mcp.AdapterError):
				mcp.inherited_lock_option(None)

	def test_inherited_project_lock_keeps_exclusive_ownership(self):
		with mcp.project_lock(self.root) as fd:
			self.assertTrue(self.handle({"operation": "catalog"})["inherited_project_lock"])
			result = mcp.handle(self.root, self.parser,
				{"operation": "file.list", "path": "incoming"}, lock_fd=fd)
			self.assertEqual(result["entries"], [])
			with self.assertRaises(mcp.AdapterError):
				self.handle({"operation": "file.list", "path": "incoming"})
			with tempfile.TemporaryFile() as other:
				with self.assertRaises(mcp.AdapterError):
					mcp.handle(self.root, self.parser,
						{"operation": "file.list", "path": "incoming"}, lock_fd=other.fileno())
			with self.assertRaises(mcp.AdapterError):
				self.handle({"operation": "file.list", "path": "incoming", "lock_fd": fd})
		self.assertEqual(self.handle({"operation": "file.list", "path": "incoming"})["entries"], [])

	def test_installed_parser_catalog(self):
		project = Path(__file__).resolve().parents[2]
		with patch.object(sys, "path", [str(project / "kit/scripts"), *sys.path]):
			from wikidebia_manage import build_parser
			actual = build_parser()
		self.assertEqual(set(mcp.exposed(actual)), mcp.COMMANDS)
		for argv in (["doctor", "--check-auth"], ["resume"],
					 ["graph-extract", "Un débat", "--lang", "fr"],
					 ["creation-context", "--stage", "graphe"],
					 ["creation-prepare", "--plan", "incoming/plan.json"],
					 ["corpus-workspace-translation-next", "debate", "--work-id", "EDIT-20261209-001"]):
			self.assertEqual(mcp.validate_command(self.root, actual, argv), argv[0])

	def test_direct_script_catalog_and_arguments(self):
		project = Path(__file__).resolve().parents[2]
		with patch.object(sys, "path", [str(project / "kit/scripts"), *sys.path]):
			from wikidebia_manage import build_parser
			actual = build_parser()
			catalog = mcp.handle(project, actual, {"operation": "catalog"})
			for command in mcp.DIRECT_COMMANDS:
				self.assertIn(command, catalog["commands"])
				self.assertEqual(catalog["entrypoints"][command], "script")
				help_text = mcp.handle(project, actual, {"operation": "command.help", "command": command})
				if command in ("deployment-mailbox-wake", "deployment-mailbox-reconcile"):
					self.assertNotIn("--work-id", help_text["help"])
				else:
					self.assertIn("--work-id", help_text["help"])
			self.assertEqual(mcp.validate_command(project, actual, ["deployment-mailbox-reconcile"]),
				"deployment-mailbox-reconcile")
			for argv in (
				["deployment-mailbox-wake"],
				["public-visibility", "debate", "--work-id", "EDIT-20261209-001"],
				["quote-index-stage", "debate", "--work-id", "EDIT-20261209-001",
				 "--index", "incoming/quotes.json", "--sha256", "a" * 64],
				["quote-auto", "debate", "--work-id", "EDIT-20261209-001"],
				["quote-bridge", "debate", "--work-id", "EDIT-20261209-001", "export"],
				["quote-bridge", "debate", "--work-id", "EDIT-20261209-001", "inspect",
				 "--request", "incoming/request.json", "--handoff", "incoming/handoff.json",
				 "--handoff-sha", "a" * 64],
				["quote-duplicates", "debate", "--work-id", "EDIT-20261209-001",
				 "--batch", "incoming/request.json", "incoming/handoff.json", "a" * 64,
				 "--public-index", "fr", "incoming/index.json", "a" * 64],
				["published-quote-review", "debate", "--work-id", "EDIT-20261209-001",
				 "--local-batch", "incoming/observations.json"],
				["published-quote-selection", "debate", "--work-id", "EDIT-20261209-001",
				 "--evidence", "incoming/evidence.json"],
				["graph-extract", "Un débat", "--output-dir", ".state/graph-extract-bilingual/test"],
			):
				self.assertEqual(mcp.validate_command(project, actual, argv), argv[0])
			for argv in (
				["deployment-mailbox-wake", "unexpected"],
				["deployment-mailbox-wake", "--project-root", "/tmp"],
				["deployment-mailbox-reconcile", "unexpected"],
				["deployment-mailbox-reconcile", "--work-id", "EDIT-1"],
				["public-visibility", "debate", "--work-id", "../secret"],
				["public-visibility", "debate", "--work-id", "EDIT-20261209-001",
				 "--project-root", "/tmp"],
				["public-visibility", "debate", "--work-id", "EDIT-20261209-001",
				 "--project-r=/tmp"],
				["quote-index-stage", "debate", "--work-id", "EDIT-20261209-001",
				 "--index", "/etc/passwd", "--sha256", "a" * 64],
				["quote-bridge", "debate", "--work-id", "EDIT-20261209-001", "inspect",
				 "--request", "/etc/passwd", "--handoff", "incoming/handoff.json", "--handoff-sha", "a" * 64],
				["quote-duplicates", "debate", "--work-id", "EDIT-20261209-001",
				 "--batch", "incoming/request.json", "../secret.json", "a" * 64],
				["quote-duplicates", "debate", "--work-id", "EDIT-20261209-001",
				 "--public-index", "fr", "private/user-password.cfg", "a" * 64],
				["published-quote-review", "debate", "--work-id", "EDIT-20261209-001",
				 "--local-batch", "/etc/passwd"],
				["published-quote-selection", "debate", "--work-id", "EDIT-20261209-001",
				 "--evidence", "private/user-password.cfg"],
				["quote-auto", "debate", "--work-id", "EDIT-20261209-001", "--resolver-root", "/tmp"],
				["quote-prepare", "debate", "--work-id", "EDIT-20261209-001"],
				["wikidebia_quote_index_stage.py"],
			):
				with self.subTest(argv=argv), self.assertRaises(mcp.AdapterError):
					mcp.validate_command(project, actual, argv)

	def test_direct_translation_catalog_and_safe_artifacts(self):
		project = Path(__file__).resolve().parents[2]
		with patch.object(sys, "path", [str(project / "kit/scripts"), *sys.path]):
			from wikidebia_manage import build_parser
			actual = build_parser()
			commands = mcp.exposed(actual, project)
			for command in ("translation-request", "translation-link-review", "translation-insertion-review"):
				self.assertIn(command, commands)
			for argv in (
				["translation-request", "--page-titles", "Argument FR", "--output", "outgoing/intake.json"],
				["translation-link-review", "--request", "incoming/request.json", "--review", "incoming/review.json"],
				["translation-insertion-review", "--request", "outgoing/intake.json", "--output", "outgoing/preview.json"],
			):
				self.assertEqual(mcp.validate_command(project, actual, argv), argv[0])
			for argv in (
				["translation-request", "--verify-request", "private/user-password.cfg"],
				["translation-link-review", "--request", "/etc/passwd"],
				["translation-insertion-review", "--request", "incoming/request.json", "--output", "corpus/entry.json"],
				["translation-request", "--page-titles", "Argument FR", "--output", "outgoing/../config/settings.json"],
				["translation-link-publication", "--request", "incoming/request.json"],
			):
				with self.subTest(argv=argv), self.assertRaises(mcp.AdapterError):
					mcp.validate_command(project, actual, argv)

	def test_selective_and_detached_translation_arguments(self):
		project = Path(__file__).resolve().parents[2]
		with patch.object(sys, "path", [str(project / "kit/scripts"), *sys.path]):
			from wikidebia_manage import build_parser
			actual = build_parser()
		digest = "a" * 64
		self.assertTrue(mcp.NEW_TRANSLATION_COMMANDS <= set(mcp.exposed(actual)))
		for command in mcp.NEW_TRANSLATION_COMMANDS:
			self.assertIn(command, mcp.handle(project, actual,
				{"operation": "command.help", "command": command})["help"])
		for argv in (
			["workflow", "Débat"],
			["workflow", "Débat", "--review-relevance"],
			["corpus-workspace-translation-relevance", "debate", "--work-id", "WORK", "--page-ids", "A0001", "A0002"],
			["corpus-workspace-translation-relevance", "debate", "--work-id", "WORK", "--review", "incoming/review.json", "--confirm-preview-sha256", digest],
			["corpus-workspace-remote-compare-selection", "debate", "--work-id", "WORK", "--confirm-preview-sha256", digest],
			["corpus-workspace-occurrence-insertion", "debate", "--work-id", "WORK", "--occurrence-id", "O0001"],
			["corpus-workspace-occurrence-insertion", "debate", "--work-id", "WORK", "--publication-from-preview-sha256", digest, "--confirm-preflight-sha256", digest],
			["translation-link-publication", "--request", "incoming/request.json", "--preview", "outgoing/preview.json", "--confirm-preflight-sha256", digest],
			["translation-insertion-publication", "--request", "incoming/request.json", "--preview", "outgoing/preview.json"],
			["translation-continue", "--request", "incoming/request.json", "--work", "debate", "WORK", "--output", "outgoing/resume.json"],
			["translation-continue", "--request", "incoming/request.json", "--resume-insertion"],
			["translation-direct-source", "--request", "incoming/request.json", "--review", "incoming/review.json", "--confirm-source-sha256", digest],
			["translation-direct-source", "--request", "incoming/request.json", "--output", "outgoing/source.json"],
			["translation-direct-source", "--prepare-quotes", digest],
			["translation-direct-review", digest, "--finalize"],
			["translation-direct-review", digest, "--select-quote-evidence", ".state/direct-translation/" + digest + "/audits/quote-resolver/published-quotes/evidence/" + digest + ".json"],
			["translation-direct-review", digest, "--collect-quote-index", "configured"],
			["translation-direct-review", digest, "--validate-render", digest],
			["translation-direct-publish", digest, digest],
			["translation-direct-publish", digest, digest, "--confirm-preflight-sha256", digest, "--refresh-quote-index=configured"],
		):
			with self.subTest(argv=argv):
				self.assertEqual(mcp.validate_command(self.root, actual, argv), argv[0])
		workflow = actual.parse_args(["--root", str(self.root), "workflow", "Débat"])
		self.assertFalse(workflow.review_relevance)
		for argv in (
			["corpus-workspace-translation-relevance", "debate", "--work-id", "../secret"],
			["corpus-workspace-translation-relevance", "debate", "--work-id", "WORK", "--page-ids", "../secret"],
			["corpus-workspace-occurrence-insertion", "debate", "--work-id", "WORK", "--review", "private/secret.json"],
			["translation-continue", "--request", "incoming/request.json", "--work", "../secret", "WORK"],
			["translation-continue", "--request", "incoming/request.json", "--resume-insertion", "--output", "corpus/resume.json"],
			["translation-direct-source", "--request", "/etc/passwd"],
			["translation-direct-source", "--request", "incoming/request.json", "--output", "corpus/source.json"],
			["translation-direct-source", "--prepare-quotes", "../secret"],
			["translation-direct-review", digest, "--collect-quote-index", "incoming/fake-resolver"],
			["translation-direct-review", digest, "--select-quote-evidence", "private/secret.json"],
			["translation-direct-review", digest, "--select-quote-evidence", "incoming/evidence.json"],
			["translation-direct-review", digest, "--select-quote-evidence", ".state/direct-translation/" + "b" * 64 + "/audits/quote-resolver/published-quotes/evidence/" + digest + ".json"],
			["translation-direct-review", digest, "--render", "../secret"],
			["translation-direct-publish", digest, digest, "--refresh-quote-index", "/tmp"],
			["translation-direct-publish", digest, digest, "--confirm-preflight-sha256", "wrong"],
			["translation-link-publication", "--request", "incoming/request.json", "--preview", "private/secret.json"],
			["graph-extract", "Débat", "--output-dir", ".state/direct-translation"],
		):
			with self.subTest(argv=argv), self.assertRaises(mcp.AdapterError):
				mcp.validate_command(self.root, actual, argv)

	def test_configured_resolver_replacement(self):
		resolver = self.root / "resolver"
		resolver.mkdir()
		with patch.dict(os.environ, {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(resolver)}):
			for command, flag in mcp.RESOLVER_FLAGS.items():
				self.assertEqual(mcp.configured_resolver_arguments(self.root, command,
					[command, flag, "configured"]), [command, flag, str(resolver)])
				self.assertEqual(mcp.configured_resolver_arguments(self.root, command,
					[command, flag + "=configured"]), [command, flag + "=" + str(resolver)])
		with patch.dict(os.environ, {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": "/nonexistent"}):
			with self.assertRaises(mcp.AdapterError):
				mcp.configured_resolver_arguments(self.root, "translation-direct-review",
					["translation-direct-review", "--collect-quote-index", "configured"])

	def test_detached_data_is_not_a_writable_receipt_store(self):
		base = ".state/direct-translation/" + "a" * 64
		draft = base + "/reviews/en/translation_review.json"
		sources = base + "/data/sources_en_working.json"
		receipt = base + "/publications/receipt.json"
		config = base + "/publications/publication-config.json"
		for name in (draft, sources, receipt, config):
			path = self.root / name
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text("{}")
		sha = hashlib.sha256(b"{}").hexdigest()
		for name in (draft, sources):
			self.assertEqual(self.handle({"operation": "file.read", "path": name,
				"encoding": "utf-8"})["content_text"], "{}")
			with self.assertRaises(mcp.AdapterError):
				self.handle({"operation": "file.put", "path": name, "content_text": "new"})
			self.handle({"operation": "file.put", "path": name,
				"content_text": "new", "expected_sha256": sha})
		self.assertEqual(self.handle({"operation": "file.read", "path": receipt,
			"encoding": "utf-8"})["content_text"], "{}")
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.read", "path": config})
		for name in (receipt, config, base + "/data/fr_content_lock.json",
				".state/direct-translation/" + "b" * 64 + "/reviews/en/translation_review.json",
				".state/direct-link-publication/" + "a" * 64 + "/authorization.json"):
			with self.subTest(name=name), self.assertRaises(mcp.AdapterError):
				self.handle({"operation": "file.put", "path": name,
					"content_text": "forged", "expected_sha256": sha})
		(self.root / receipt).unlink()
		(self.root / receipt).symlink_to(self.root / "private/user-password.cfg")
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.read", "path": receipt})

	def test_direct_run_uses_fixed_entrypoint(self):
		(self.root / ".venv/bin").mkdir(parents=True)
		(self.root / ".venv/bin/python").touch()
		(self.root / "kit/scripts").mkdir(parents=True)
		entrypoint = self.root / "kit/scripts/wikidebia_public_visibility.py"
		entrypoint.touch()
		selected = argparse.ArgumentParser()
		selected.add_argument("--project-root", type=Path)
		selected.add_argument("debate_id")
		selected.add_argument("--work-id", required=True)
		def fake_run(argv, **kwargs):
			self.assertEqual(argv[4], str(entrypoint))
			self.assertEqual(argv[5:], ["--project-root", str(self.root), "debate", "--work-id", "EDIT-1"])
			self.assertFalse(kwargs["shell"])
			kwargs["stdout"].write(b"result")
			return subprocess.CompletedProcess(argv, 0)
		with patch.object(mcp, "selected_parser", return_value=selected), patch.object(mcp.subprocess, "run", side_effect=fake_run):
			result = self.handle({"operation": "command.run",
				"argv": ["public-visibility", "debate", "--work-id", "EDIT-1"]})
		self.assertEqual(result["returncode"], 0)

	def test_command_arguments(self):
		for argv in (
			["upgrade"], ["unreviewed-command"], ["sh", "-c", "anything"],
			["doctor", "--root", "/tmp"], ["doctor", "--check-a"],
			["graph-extract", "Debate", "--output-dir", "private"],
			["graph-extract", "Debate", "--output-dir", "/etc"],
			["graph-extract", "Debate", "--family", "wikipedia"],
			["graph-extract", "Debate", "--lang", "de"],
			["graph-extract", "Debate", "--slug", "../other"],
			["creation-prepare", "--plan", "private/user-password.cfg"],
			["corpus-init-from-snapshot", "--skip-validation"],
		):
			with self.subTest(argv=argv), self.assertRaises(mcp.AdapterError):
				mcp.validate_command(self.root, self.parser, argv)
		self.assertEqual("graph-extract", mcp.validate_command(self.root, self.parser,
			["graph-extract", "Un titre avec ; et /", "--output-dir", "outgoing/run"]))

	def test_run_uses_installed_entrypoint_and_literal_arguments(self):
		(self.root / ".venv/bin").mkdir(parents=True)
		(self.root / ".venv/bin/python").touch()
		(self.root / "kit/scripts").mkdir(parents=True)
		(self.root / "kit/scripts/wikidebia_manage.py").touch()
		def fake_run(argv, **kwargs):
			self.assertFalse(kwargs["shell"])
			self.assertEqual(kwargs["cwd"], self.root)
			self.assertEqual(argv[-3:], ["graph-extract", "A; $(echo B)", "--lang=fr"])
			self.assertEqual(argv[0], str(self.root / ".venv/bin/python"))
			self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
			kwargs["stdout"].write(b"result")
			return subprocess.CompletedProcess(argv, 3)
		with patch.object(mcp.subprocess, "run", side_effect=fake_run):
			result = self.handle({"operation": "command.run",
				"argv": ["graph-extract", "A; $(echo B)", "--lang=fr"]})
		self.assertEqual(result["returncode"], 3)
		self.assertEqual(result["stdout"]["text"], "result")

	def test_upload_and_paginated_read(self):
		put = {"operation": "file.put", "path": "incoming/data.txt",
			   "content_base64": base64.b64encode(b"abcdef").decode()}
		receipt = self.handle(put)
		with self.assertRaises(mcp.AdapterError):
			self.handle(put)
		read = self.handle({"operation": "file.read", "path": put["path"], "limit": 2})
		self.assertEqual(read["sha256"], receipt["sha256"])
		self.assertEqual(base64.b64decode(read["content_base64"]), b"ab")
		self.assertEqual(read["next_offset"], 2)
		read = self.handle({"operation": "file.read", "path": put["path"], "offset": 2})
		self.assertEqual(base64.b64decode(read["content_base64"]), b"cdef")
		self.assertIsNone(read["next_offset"])
		self.handle(dict(put, expected_sha256=receipt["sha256"]))
		self.assertEqual(self.handle({"operation": "file.list", "path": "incoming"})["entries"],
			[{"name": "data.txt", "kind": "file", "bytes": 6}])

	def test_utf8_transfer_and_byte_cursors(self):
		path = "incoming/texte.txt"
		value = "aé𐐷b"
		put = {"operation": "file.put", "path": path, "content_text": value}
		receipt = self.handle(put)
		self.assertEqual(receipt["sha256"], hashlib.sha256(value.encode()).hexdigest())
		first = self.handle({"operation": "file.read", "path": path, "encoding": "utf-8", "limit": 4})
		self.assertEqual(first["content_text"], "aé")
		self.assertEqual(first["next_offset"], 3)
		second = self.handle({"operation": "file.read", "path": path, "encoding": "utf-8",
			"offset": first["next_offset"], "version": first["version"]})
		self.assertEqual(second["content_text"], "𐐷b")
		self.assertIsNone(second["next_offset"])
		with self.assertRaises(mcp.AdapterError):
			self.handle(dict(put, content_base64="YQ=="))
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.read", "path": path, "encoding": "utf-8", "offset": 2})
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.read", "path": path, "encoding": "utf-8", "offset": 3, "limit": 1})
		(self.root / "incoming/binary.txt").write_bytes(b"\xff")
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.read", "path": "incoming/binary.txt", "encoding": "utf-8"})

	def test_download_version_refuses_modified_file(self):
		target = self.root / "incoming/file.txt"
		target.write_text("abcdef")
		first = self.handle({"operation": "file.read", "path": "incoming/file.txt", "limit": 2})
		second = self.handle({"operation": "file.read", "path": "incoming/file.txt",
			"offset": first["next_offset"], "version": first["version"]})
		self.assertEqual(base64.b64decode(second["content_base64"]), b"cdef")
		target.write_text("uvwxyz")
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.read", "path": "incoming/file.txt",
				"offset": first["next_offset"], "version": first["version"]})

	def test_no_private_or_symlink_access(self):
		(self.root / "incoming/link.txt").symlink_to(self.root / "private/user-password.cfg")
		for path in ("private/user-password.cfg", "incoming/../private/user-password.cfg",
					 "incoming/link.txt", "/etc/passwd"):
			with self.subTest(path=path), self.assertRaises(mcp.AdapterError):
				self.handle({"operation": "file.read", "path": path})
		self.assertEqual(self.handle({"operation": "file.list", "path": "incoming"})["entries"], [])
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.put", "path": "kit/scripts/new.py", "content_base64": "YQ=="})
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.put", "path": ".state/workflows/a/workflow.json", "content_base64": "YQ=="})
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.put", "path": ".state/editorial-workspaces/a/receipt.json", "content_base64": "YQ=="})

	def test_review_files_and_lock(self):
		result = self.handle({"operation": "file.put",
			"path": ".state/editorial-workspaces/debate/work/reviews/fr/review.json", "content_base64": "e30="})
		self.assertEqual(result["bytes"], 2)
		vocabulary = ".state/editorial-workspaces/debate/work/data/keyword_vocabulary_working.json"
		self.handle({"operation": "file.put", "path": vocabulary, "content_base64": "e30="})
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.put",
				"path": ".state/editorial-workspaces/debate/work/audits/reviews/fake.json",
				"content_base64": "e30="})
		with mcp.project_lock(self.root):
			with self.assertRaises(mcp.AdapterError):
				self.handle({"operation": "file.list", "path": "incoming"})
		self.assertEqual(self.handle({"operation": "file.list", "path": "incoming"})["entries"], [])

	def test_resumable_upload_and_no_overwrite(self):
		content = b"first second"
		begin = {"operation": "file.upload.begin", "upload_id": "a" * 32,
			"path": "incoming/large.zip", "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
		self.assertEqual(self.handle(begin)["received"], 0)
		append = {"operation": "file.upload.append", "upload_id": begin["upload_id"],
			"offset": 0, "content_base64": base64.b64encode(content[:5]).decode()}
		self.assertEqual(self.handle(append)["received"], 5)
		self.assertEqual(self.handle(append)["received"], 5)
		self.assertEqual(self.handle(begin)["received"], 5)
		with self.assertRaises(mcp.AdapterError):
			self.handle(dict(append, content_base64="YQ=="))
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.upload.commit", "upload_id": begin["upload_id"]})
		self.handle(dict(append, offset=5, content_base64=base64.b64encode(content[5:]).decode()))
		target = self.root / begin["path"]
		self.assertFalse(target.exists())
		self.handle({"operation": "file.upload.commit", "upload_id": begin["upload_id"]})
		self.assertEqual(target.read_bytes(), content)
		self.assertEqual(self.handle({"operation": "file.upload.commit", "upload_id": begin["upload_id"]})["state"], "committed")
		self.assertEqual(self.handle(begin)["state"], "committed")
		with self.assertRaises(mcp.AdapterError):
			self.handle(dict(begin, upload_id="b" * 32))
		with self.assertRaises(mcp.AdapterError):
			self.handle(dict(begin, upload_id="c" * 32, path="private/user-password.cfg"))

	def test_upload_expiry_reclaims_only_private_data_and_preserves_identity(self):
		content = "été".encode()
		begin = {"operation": "file.upload.begin", "upload_id": "a" * 32,
			"path": "incoming/expiry.txt", "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
		self.handle(begin)
		self.handle({"operation": "file.upload.append", "upload_id": begin["upload_id"],
			"offset": 0, "content_text": "été"})
		fresh = dict(begin, upload_id="b" * 32, path="incoming/fresh.txt")
		self.handle(fresh)
		directory = self.root / "private/mcp-uploads"
		old = directory / begin["upload_id"]
		stale = time.time() - mcp.UPLOAD_IDLE_TTL - 60
		for name in ("data", "metadata.json"):
			os.utime(old / name, (stale, stale))
		# A destination may already exist after a crash during commit.
		target = self.root / begin["path"]
		target.write_bytes(content)
		result = self.handle({"operation": "maintenance"})
		self.assertEqual(result["expired"], 1)
		self.assertEqual(result["reclaimed_bytes"], len(content))
		self.assertEqual(target.read_bytes(), content)
		self.assertFalse((old / "data").exists())
		status = self.handle({"operation": "file.upload.status", "upload_id": begin["upload_id"]})
		self.assertEqual(status["state"], "aborted")
		self.assertIn("expired_at", status)
		self.assertEqual(self.handle(begin)["state"], "aborted")
		self.assertEqual(self.handle(fresh)["state"], "open")
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.upload.commit", "upload_id": begin["upload_id"]})
		self.assertEqual(self.handle({"operation": "file.upload.gc"})["expired"], 0)

	def test_upload_gc_removes_abandoned_staging_and_keeps_unknown_files(self):
		directory = mcp.upload_directory(self.root)
		stage = directory / ".upload-abcdefgh"
		stage.mkdir(mode=0o700)
		data = stage / "data"
		data.touch(mode=0o600)
		stale = time.time() - mcp.UPLOAD_IDLE_TTL - 60
		os.utime(data, (stale, stale))
		os.utime(stage, (stale, stale))
		unsafe = directory / ".upload-ijklmnop"
		unsafe.mkdir(mode=0o700)
		(unsafe / "unexpected").write_text("keep")
		result = self.handle({"operation": "file.upload.gc"})
		self.assertEqual(result["staging_removed"], 1)
		self.assertEqual(result["skipped"], 1)
		self.assertFalse(stage.exists())
		self.assertTrue((unsafe / "unexpected").exists())

	def test_upload_commit_refuses_changed_destination(self):
		content = b"new"
		begin = {"operation": "file.upload.begin", "upload_id": "d" * 32,
			"path": "incoming/file.txt", "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
		self.handle(begin)
		self.handle({"operation": "file.upload.append", "upload_id": begin["upload_id"],
			"offset": 0, "content_base64": base64.b64encode(content).decode()})
		target = self.root / begin["path"]
		target.write_text("external")
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "file.upload.commit", "upload_id": begin["upload_id"]})
		self.assertEqual(target.read_text(), "external")
		self.assertEqual(self.handle({"operation": "file.upload.abort", "upload_id": begin["upload_id"]})["state"], "aborted")

	def test_progressive_output_filters_complete_lines(self):
		with patch.dict(os.environ, {"WIKIDEBIA_FR_BOT_PASSWORD": "private-fixture-password"}):
			filter = mcp.OutputFilter(self.root)
			with tempfile.TemporaryFile() as stream:
				events = []
				progress = mcp.ProgressiveOutput(stream, "stdout", filter, events.append)
				stream.write(b"progress private-fixture-")
				stream.flush()
				progress.poll()
				self.assertEqual(events, [])
				stream.write(b"password\nsecond\n")
				stream.flush()
				progress.poll()
				self.assertEqual(events[0]["text"], "progress [redacted]")
				self.assertEqual(events[1]["text"], "second")
				self.assertNotIn("private-fixture-password", mcp.output_tail(stream, filter)["text"])

	def test_password_selector_literals_do_not_redact_ordinary_words(self):
		pywikibot = self.root / "private/pywikibot"
		pywikibot.mkdir()
		(pywikibot / "user-config.py").write_text(
			'family = "wikidebates"\n'
			'mylang = "fr"\n'
			'usernames["wikidebates"]["en"] = "FixtureUser"\n')
		(pywikibot / "user-password.cfg").write_text(
			'("en", "wikidebates", "FixtureUser", BotPassword("FixtureBot", "fake-secret"))\n'
			'("fr", "wikidebates", "FixtureUser", BotPassword("FixtureBot", "other-secret"))\n')
		filter = mcp.OutputFilter(self.root)
		self.assertTrue(filter.raw_allowed)
		line = '"en": "environment credentials requirements fr wikidebates"'
		self.assertEqual(filter.text(line), line)
		for value in ("FixtureUser", "FixtureBot", "fake-secret", "other-secret"):
			self.assertEqual(filter.text(value), "[redacted]")

	def test_identical_structural_and_credential_value_is_still_secret(self):
		pywikibot = self.root / "private/pywikibot"
		pywikibot.mkdir()
		(pywikibot / "user-password.cfg").write_text(
			'("en", "wikidebates", "fr", BotPassword("red", "en"))\n')
		filter = mcp.OutputFilter(self.root)
		self.assertTrue(filter.raw_allowed)
		for value in ("fr", "red", "en"):
			self.assertEqual(filter.text(value), "[redacted]")
		self.assertEqual(filter.text("fr red en"), "[redacted] [redacted] [redacted]")

	def test_local_bot_login_base_and_encoded_forms_are_redacted(self):
		pywikibot = self.root / "private/pywikibot"
		pywikibot.mkdir()
		(pywikibot / "user-password.cfg").write_text(
			'("fr", "wikidebates", "Fixture User@FixtureBot", "fake&secret")\n')
		filter = mcp.OutputFilter(self.root)
		for value in ("Fixture User", "Fixture%20User", "Fixture+User",
				"Fixture User@FixtureBot", "Fixture%20User%40FixtureBot", "fake%26secret"):
			self.assertEqual(filter.text(value), "[redacted]")

	def test_unknown_password_tuple_values_are_not_exempted(self):
		pywikibot = self.root / "private/pywikibot"
		pywikibot.mkdir()
		(pywikibot / "user-password.cfg").write_text('("en", "wikidebates")\n')
		filter = mcp.OutputFilter(self.root)
		self.assertEqual(filter.text("en wikidebates"), "[redacted] [redacted]")

	def test_unreviewable_private_configuration_withholds_raw_output(self):
		pywikibot = self.root / "private/pywikibot"
		pywikibot.mkdir()
		(pywikibot / "user-config.py").write_text("password = load_external()")
		filter = mcp.OutputFilter(self.root)
		self.assertFalse(filter.raw_allowed)
		self.assertNotIn("private fixture", filter.text("private fixture"))

	def test_unknown_request_fields(self):
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "command.run", "argv": ["doctor"], "env": {"TOKEN": "bad"}})
		with self.assertRaises(mcp.AdapterError):
			self.handle({"operation": "command.run", "argv": ["doctor"], "cwd": "/tmp"})


if __name__ == "__main__":
	unittest.main()
