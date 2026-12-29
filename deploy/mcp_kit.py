"""Local JSON adapter for a trusted, authenticated MCP collector.

Not a network service or an authorization issuer. Run as the existing project
owner, using the deployed Python environment, not as root.
"""
from __future__ import annotations

import argparse
import ast
import base64
import contextlib
import fcntl
import hashlib
import io
import importlib
import json
import os
import re
import shutil
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, quote_plus


SCOPE = "wikidebates:wikidebia:operate"
# The OAuth scope does not change when an editorial CLI is added here.
# Review new entrypoints and their argument contract with the kit release.
COMMANDS = frozenset("""
doctor graph-extract resume workflow review-import workflow-publish
workflow-status workflow-reconcile publish update tag-translated-fr
creation-prepare creation-init creation-measure creation-library-build
creation-package creation-import creation-context creation-next creation-status
corpus-init-from-snapshot corpus-review-graph corpus-promote
corpus-workspace-init corpus-workspace-review corpus-workspace-content-review
corpus-workspace-translation corpus-workspace-semantic-convergence
corpus-workspace-render corpus-workspace-release corpus-workspace-remote-compare
corpus-workspace-recover-interrupted corpus-workspace-finalize publish-preserved
corpus-workspace-reconcile-publication corpus-workspace-prove-fr-relation-pageids
corpus-workspace-reconcile-offline-bilingual corpus-workspace-status
corpus-workspace-translation-worklist corpus-workspace-translation-packet
corpus-workspace-translation-next corpus-workspace-translation-context
corpus-workspace-translation-resume corpus-workspace-translation-fragment
corpus-workspace-translation-checkpoint corpus-workspace-translation-preflight
corpus-workspace-translation-patch corpus-translation-memory
translation-request translation-link-review translation-insertion-review
translation-link-publication translation-insertion-publication translation-continue
translation-direct-source translation-direct-review translation-direct-publish
corpus-workspace-translation-relevance corpus-workspace-occurrence-insertion
corpus-workspace-remote-compare-selection
corpus-external-deletion-accept corpus-external-deletion-revoke
corpus-external-deletion-export corpus-external-deletion-import
corpus-workspace-plan-review corpus-workspace-plan-execute
corpus-workspace-approved-preflight corpus-workspace-close
continuity-sync pretranslation-benchmark state-maintenance storage-dedup
""".split())
# Additional reviewed installed scripts; their original parser is authoritative.
DIRECT_COMMANDS = {
	"deployment-mailbox-wake": "wikidebia_deployment_mailbox_wake",
	"public-visibility": "wikidebia_public_visibility",
	"quote-index-stage": "wikidebia_quote_index_stage",
	"quote-auto": "wikidebia_quote_auto",
	"quote-bridge": "wikidebia_quote_bridge",
	"quote-duplicates": "wikidebia_quote_duplicates",
	"published-quote-review": "wikidebia_published_quote_review",
	"published-quote-selection": "wikidebia_published_quote_selection",
	"deployment-mailbox-reconcile": "wikidebia_deployment_mailbox_reconcile",
}
WORK_ROOTS = (
	"incoming", "outgoing", "corpus", "plans", "archives",
	".state/graph-extract", ".state/graph-extract-bilingual", ".state/corpus-builds",
	".state/editorial-workspaces",
	".state/workflows", ".state/final-publication", ".state/resume",
	".state/resume-checkpoints", ".state/generated-update",
	".state/creation-init", ".state/creation-import", ".state/creation-context",
	".state/corpus-releases", ".state/corpus-promotions", ".state/fr-publication",
	".state/published", ".state/receipts",
)
# Separate detached data access from general CLI path arguments. Receipts,
# locks, renders and packets are readable but never client-writable.
DETACHED_ROOT = ".state/direct-translation"
READ_ROOTS = WORK_ROOTS + (DETACHED_ROOT, ".state/direct-link-publication",
	".state/direct-insertion-publication")
PATH_ROOTS = WORK_ROOTS + ("translation-memory", "continuity")
WRITE_ROOTS = ("incoming", "corpus", ".state/editorial-workspaces", ".state/corpus-builds",
	DETACHED_ROOT)
DETACHED_EDITABLE = {("reviews", "en", "translation_review.json"),
	("data", "sources_en_working.json")}
RESOLVER_FLAGS = {"translation-direct-review": "--collect-quote-index",
	"translation-direct-publish": "--refresh-quote-index"}
NEW_TRANSLATION_COMMANDS = frozenset("""
translation-link-publication translation-insertion-publication translation-continue
translation-direct-source translation-direct-review translation-direct-publish
corpus-workspace-translation-relevance corpus-workspace-occurrence-insertion
corpus-workspace-remote-compare-selection
""".split())
BLOCKED_NAMES = {
	"private", "configs", "config", "apicache", "logs", ".git", ".venv",
	"user-config.py", "user-password.cfg", "throttle.ctrl", ".gitconfig-wikidebia",
	"runtime-requirements.sha256", "deployed-commit",
}
IDENTIFIERS = {
	"debate_id", "debate_identifier", "work_id", "short_code", "slug",
	"comparison_id", "interrupted_comparison_id", "batch_id", "node_id",
	"page_id", "unit_id",
}
MAX_REQUEST = 12 * 1024 * 1024
MAX_UPLOAD = 8 * 1024 * 1024
MAX_READ = 64 * 1024
MAX_OUTPUT = 128 * 1024
MAX_LIST = 200
MAX_CHUNK = 512 * 1024
MAX_ARCHIVE = 1024 * 1024 * 1024
MAX_ACTIVE_UPLOADS = 8
UPLOAD_IDLE_TTL = 7 * 24 * 60 * 60


class AdapterError(ValueError):
	pass


def number(value, lower, upper):
	if type(value) is not int or not lower <= value <= upper:
		raise AdapterError("Invalid integer bound")
	return value


def within(path, roots):
	return any(path == Path(prefix) or Path(prefix) in path.parents for prefix in roots)


def data_path(root, value, roots=PATH_ROOTS, *, relative_only=False):
	if not isinstance(value, (str, Path)) or not str(value) or "\x00" in str(value):
		raise AdapterError("Invalid data path")
	path = Path(value)
	if ".." in path.parts or (relative_only and path.is_absolute()):
		raise AdapterError("Only project data paths are accepted")
	try:
		relative = path.relative_to(root) if path.is_absolute() else path
	except ValueError as exc:
		raise AdapterError("Only project data paths are accepted") from exc
	if not within(relative, roots):
		raise AdapterError("Path outside authorized project data")
	current = root
	for part in relative.parts:
		if (part.casefold() in BLOCKED_NAMES or part.casefold() in {"cookies", "secrets", ".env"}
				or part.lower().endswith((".lwp", ".pem", ".key", ".cfg", ".p12", ".pfx", ".env"))):
			raise AdapterError("Private configuration or runtime file")
		current /= part
		if current.is_symlink():
			raise AdapterError("Symbolic links are not accepted")
	return current


def identifier(value):
	if (not isinstance(value, str) or not value or len(value) > 255
			or value.startswith((".", "-")) or any(c in value for c in "/\\*?[]")
			or any(ord(c) < 32 or ord(c) == 127 for c in value)):
		raise AdapterError("Invalid project identifier")


def leaves(value):
	if isinstance(value, (tuple, list)):
		for item in value:
			yield from leaves(item)
	elif value is not None:
		yield value


def command_parsers(parser):
	for action in parser._actions:
		if isinstance(action, argparse._SubParsersAction):
			return action.choices
	raise AdapterError("The installed kit does not expose a command parser")


def direct_entrypoint(root, command):
	module_name = DIRECT_COMMANDS.get(command)
	if module_name is None:
		return None
	path = root / "kit/scripts" / (module_name + ".py")
	if path.is_file() and not path.is_symlink():
		return path
	return None


def exposed(parser, root=None):
	names = COMMANDS.intersection(command_parsers(parser))
	if root is not None:
		names = names.union(name for name in DIRECT_COMMANDS if direct_entrypoint(root, name))
	return sorted(names)


def selected_parser(root, parser, command):
	entrypoint = direct_entrypoint(root, command)
	if entrypoint is not None:
		module = importlib.import_module(DIRECT_COMMANDS[command])
		if Path(module.__file__).resolve() != entrypoint.resolve():
			raise AdapterError("Unexpected direct command module")
		return module.build_parser()
	return command_parsers(parser)[command]


def validate_command(root, parser, argv):
	if (not isinstance(argv, list) or not argv or len(argv) > 256
			or any(not isinstance(a, str) or len(a) > 65536 or "\x00" in a for a in argv)):
		raise AdapterError("argv must be a nonempty array of bounded strings")
	command = argv[0]
	if command not in exposed(parser, root):
		raise AdapterError("Command not exposed by this kit release")
	if any(a.split("=", 1)[0] in {"--root", "--project-root"} for a in argv[1:]):
		raise AdapterError("Project root cannot be overridden")
	if "--help" in argv[1:] or "-h" in argv[1:]:
		raise AdapterError("Use command.help to obtain usage")
	direct = direct_entrypoint(root, command) is not None
	selected = selected_parser(root, parser, command)
	selected.allow_abbrev = False
	parser.allow_abbrev = False
	# Validate with the installed command's own parser; never execute here.
	with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
		try:
			if direct:
				args = selected.parse_args(["--project-root", str(root), *argv[1:]])
			else:
				args = parser.parse_args(["--root", str(root), *argv])
		except SystemExit as exc:
			raise AdapterError("Invalid command arguments; consult command.help") from exc
	if direct:
		if args.project_root != root:
			raise AdapterError("Project root override")
	elif args.command != command or args.root != root:
		raise AdapterError("Command or root override")
	if getattr(args, "skip_validation", False):
		raise AdapterError("The kit's validation may not be disabled through MCP")
	if getattr(args, "family", "wikidebates") != "wikidebates":
		raise AdapterError("Only the Wikidebates family is accepted")
	if getattr(args, "lang", "fr") not in {"fr", "en"}:
		raise AdapterError("Only the French and English wikis are accepted")
	# The original duplicate-audit parser uses mixed string tuples rather
	# than Path values. Validate exactly the path positions, not the digest.
	if command == "quote-duplicates":
		for request, handoff, _ in args.batch:
			data_path(root, request)
			data_path(root, handoff)
		for lang, index, _ in args.public_index:
			if lang not in {"fr", "en"}:
				raise AdapterError("Only the French and English wikis are accepted")
			data_path(root, index)
	if command == "translation-continue" and args.work:
		for value in args.work:
			identifier(value)
	for key, value in vars(args).items():
		if key in {"root", "project_root", "command"}:
			continue
		for item in leaves(value):
			if command in NEW_TRANSLATION_COMMANDS and (key.endswith("sha256") or key in {
					"prepare_quotes", "convergence", "render", "validate_render"}):
				if not valid_digest(item):
					raise AdapterError("Invalid translation digest")
			elif key in {"collect_quote_index", "refresh_quote_index"} and command in RESOLVER_FLAGS:
				if item != Path("configured"):
					raise AdapterError("Use configured, not a client-selected resolver path")
			elif key == "select_quote_evidence" and command == "translation-direct-review":
				if not valid_digest(args.request_sha256):
					raise AdapterError("Invalid detached request digest")
				directory = Path(DETACHED_ROOT) / args.request_sha256 / "audits/quote-resolver/published-quotes/evidence"
				path = data_path(root, item, roots=(directory,))
				if path.parent != root / directory or path.suffix != ".json" or not valid_digest(path.stem):
					raise AdapterError("Use exact kit-generated evidence in the detached request")
			elif key in {"page_ids", "standalone_page_ids", "occurrence_id"} and command in NEW_TRANSLATION_COMMANDS:
				identifier(item)
			elif key == "output" and command in {"translation-request", "translation-link-review",
					"translation-insertion-review", "translation-continue", "translation-direct-source"}:
				data_path(root, item, roots=("outgoing",))
			elif isinstance(item, Path) or key in {"corpus", "pair", "plan"}:
				data_path(root, item)
			elif key == "archive" and command != "update":
				data_path(root, item)
			elif key in IDENTIFIERS or (key == "archive" and command == "update"):
				identifier(item)
	return command


@contextlib.contextmanager
def project_lock(root, inherited=None):
	# Reuse the lock of deploy/update.sh and the publication relay. A trusted
	# local worker may hold it before loading this interpreter and hand over
	# the same open file description. No unlock/relock gap is introduced.
	lock = root / ".git" / "wikidebia-deploy.lock"
	if lock.parent.resolve() != lock.parent:
		raise AdapterError("Unsafe deployment lock directory")
	fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600) if inherited is None else inherited
	try:
		info = os.fstat(fd)
		target = lock.lstat()
		if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
				or info.st_nlink != 1 or info.st_mode & 0o022
				or (info.st_dev, info.st_ino) != (target.st_dev, target.st_ino)
				or not stat.S_ISREG(target.st_mode)):
			raise AdapterError("Unsafe deployment lock")
		try:
			fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError as exc:
			raise AdapterError("Project busy; retry after the current operation") from exc
		yield fd
	finally:
		if inherited is None:
			os.close(fd)


def credential_literals(tree, *, configuration):
	"""Ignore only proven structural wiki selectors, never credential values.

	The same short string may occur both as a language selector and as a real
	credential. Exclude individual AST nodes, not values globally.
	"""
	structural = set()
	def literal(node, allowed):
		return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in allowed

	if configuration:
		for node in tree.body:
			if isinstance(node, ast.Assign) and len(node.targets) == 1:
				target = node.targets[0]
				if isinstance(target, ast.Name):
					allowed = {"family": {"wikidebates"}, "mylang": {"fr", "en"}}.get(target.id, set())
					if literal(node.value, allowed):
						structural.add(node.value)
				# Pywikibot's usual usernames[family][code] = username.
				while isinstance(target, ast.Subscript):
					index = target.slice
					base = target.value
					if isinstance(base, ast.Name) and base.id in {"usernames", "family_files"}:
						if literal(index, {"wikidebates"}):
							structural.add(index)
					elif (isinstance(base, ast.Subscript) and isinstance(base.value, ast.Name)
							and base.value.id == "usernames" and literal(base.slice, {"wikidebates"})):
						if literal(index, {"fr", "en"}):
							structural.add(index)
					target = base
	else:
		for statement in tree.body:
			# Pywikibot password entries: (code, family, username, secret),
			# (family, username, secret), or (username, secret).
			if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Tuple):
				continue
			items = statement.value.elts
			if len(items) == 4 and literal(items[0], {"fr", "en", "*"}):
				if literal(items[1], {"wikidebates", "*"}):
					structural.update(items[:2])
			elif len(items) == 3 and literal(items[0], {"wikidebates", "*"}):
				structural.add(items[0])
	values = {node.value for node in ast.walk(tree)
		if isinstance(node, ast.Constant) and isinstance(node.value, str)
		and node.value and node not in structural}
	return values


class OutputFilter:
	"""Keep local credential values in memory only; never export private config.

	The trusted kit remains responsible for not writing credentials into data.
	Raw credential-bearing or unreviewable lines are not returned, even in
	progress events. This filter is deliberately conservative.
	"""
	SENSITIVE = re.compile(
		r"(?i)(authorization\s*[:=]|(?:set[-_ ]?)?cookie\s*[:=]|"
		r"(?:password|passwd|botpassword|secret|(?:csrf|login|access|refresh|api)[-_ ]?token)"
		r"\s*['\"]?\s*[:=]|user-password\.cfg|user-config\.py|"
		r"(?:expected|actual|login|bot)[-_ ]?user(?:name)?\s*['\"]?\s*[:=]|"
		r"private[/\\]pywikibot)"
	)

	def __init__(self, root):
		values = set()
		self.raw_allowed = True
		for name, value in os.environ.items():
			if name.startswith(("WIKIDEBIA_", "PYWIKIBOT_")) and any(
				word in name.upper() for word in ("TOKEN", "PASSWORD", "USERNAME", "SECRET", "COOKIE", "KEY")
			) and value:
				values.add(value)
				if "USERNAME" in name:
					values.add(value.partition("@")[0])
		# Parse local configuration as syntax, never execute it to obtain secrets.
		# A dynamic or unreadable local credential file suppresses raw output.
		private = root / "private/pywikibot"
		paths = [private / "user-config.py", private / "user-password.cfg"]
		try:
			if private.is_dir():
				for path in private.iterdir():
					if path.suffix.casefold() in {".cfg", ".password", ".passwd"} and path not in paths:
						paths.append(path)
			for path in paths:
				if not path.exists() and not path.is_symlink():
					continue
				if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
					raise ValueError("unreviewable credential source")
				tree = ast.parse(path.read_text(encoding="utf-8"))
				values.update(credential_literals(tree, configuration=path.name == "user-config.py"))
				if path.name == "user-config.py":
					for node in ast.walk(tree):
						if isinstance(node, ast.Call) and not (
							isinstance(node.func, ast.Name) and node.func.id in {"BotPassword", "set", "dict"}
						):
							self.raw_allowed = False
				else:
					if any(isinstance(node, ast.Call) and not (
						isinstance(node.func, ast.Name) and node.func.id == "BotPassword"
					) for node in ast.walk(tree)):
						self.raw_allowed = False
			settings = root / "config/wikidebia.local.json"
			if settings.exists():
				if settings.is_symlink() or settings.stat().st_size > 1024 * 1024:
					raise ValueError("unreviewable local settings")
				users = json.loads(settings.read_text(encoding="utf-8")).get("expected_users", {})
				values.update(value for value in users.values() if isinstance(value, str) and value)
		except (OSError, ValueError, SyntaxError, UnicodeError, AttributeError):
			self.raw_allowed = False
		# A BotPassword login can appear as either the full name or its base.
		values.update(value.partition("@")[0] for value in tuple(values) if "@" in value)
		variants = set()
		for value in values:
			if value:
				variants.update((value, quote(value, safe=""), quote_plus(value),
					json.dumps(value, ensure_ascii=False)[1:-1],
					json.dumps(value, ensure_ascii=True)[1:-1]))
		self.values = sorted((value for value in variants if value), key=len, reverse=True)
		# Redact each original occurrence once; a short credential must not
		# match the redaction marker inserted for another credential.
		self.pattern = re.compile("|".join(map(re.escape, self.values))) if self.values else None

	def text(self, value):
		if not self.raw_allowed:
			return "[raw output withheld: local credential configuration could not be statically reviewed]"
		if self.SENSITIVE.search(value):
			return "[credential-related line withheld]"
		if self.pattern is not None:
			value = self.pattern.sub("[redacted]", value)
		# Prevent control/terminal escape sequences from becoming live UI output.
		return "".join(c if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127) else " " for c in value)


def output_tail(stream, output_filter=None):
	# A truncated tail must begin at a complete line, not in a secret value.
	stream.flush()
	size = os.fstat(stream.fileno()).st_size
	start = max(0, size - MAX_OUTPUT)
	stream.seek(start)
	raw = stream.read(MAX_OUTPUT)
	if start:
		_, separator, raw = raw.partition(b"\n")
		if not separator:
			raw = b""
	output_filter = output_filter or OutputFilter(Path.cwd())
	text = "\n".join(output_filter.text(line) for line in raw.decode("utf-8", errors="replace").split("\n"))
	return {"text": text, "bytes": size, "truncated": size > MAX_OUTPUT}


class ProgressiveOutput:
	"""Read append-only temp logs with pread; never split a line before filtering."""
	def __init__(self, stream, name, output_filter, emit):
		self.stream = stream
		self.name = name
		self.output_filter = output_filter
		self.emit = emit
		self.offset = 0
		self.pending = bytearray()
		self.oversize = False
		self.last_report = 0

	def send(self):
		if self.oversize:
			text = "[oversized output line withheld; final result remains available]"
		else:
			text = self.output_filter.text(self.pending.decode("utf-8", errors="replace"))
		self.pending.clear()
		self.oversize = False
		if len(text.encode("utf-8")) > 8192:
			text = "[oversized output line withheld; final result remains available]"
		if text:
			self.emit({"event": "output", "stream": self.name, "text": text})

	def poll(self, final=False):
		# Limit work per poll; on exit continue to EOF. No deadline on commands.
		budget = 1024 * 1024
		while budget > 0 or final:
			raw = os.pread(self.stream.fileno(), min(65536, max(1, budget)) if not final else 65536, self.offset)
			if not raw:
				break
			self.offset += len(raw)
			budget -= len(raw)
			if not self.output_filter.raw_allowed:
				continue
			parts = raw.split(b"\n")
			for i, part in enumerate(parts):
				if not self.oversize:
					if len(self.pending) + len(part) > MAX_OUTPUT:
						self.pending.clear()
						self.oversize = True
					else:
						self.pending.extend(part)
				if i < len(parts) - 1:
					self.send()
		if final and (self.pending or self.oversize):
			self.send()
		if not self.output_filter.raw_allowed and self.offset != self.last_report:
			self.emit({"event": "output", "stream": self.name,
				"text": f"[{self.offset} bytes produced; raw output withheld]"})
			self.last_report = self.offset


def configured_resolver_arguments(root, command, argv):
	"""Resolve only the installation's trusted resolver, never a request path."""
	flag = RESOLVER_FLAGS.get(command)
	if flag is None:
		return argv
	result = list(argv)
	for i, arg in enumerate(argv):
		if arg == flag or arg.startswith(flag + "="):
			value = os.environ.get("WIKIDEBIA_QUOTE_RESOLVER_ROOT")
			resolver = Path(value) if value else root / ".state/quote-resolver-code"
			if not resolver.is_absolute() or not resolver.is_dir():
				raise AdapterError("Configured quote resolver unavailable")
			if arg == flag:
				result[i + 1] = str(resolver)
			else:
				result[i] = flag + "=" + str(resolver)
	return result


def run_command(root, parser, argv, fd, emit=None):
	command = validate_command(root, parser, argv)
	argv = configured_resolver_arguments(root, command, argv)
	direct = direct_entrypoint(root, command)
	entrypoint = direct or (root / "kit/scripts/wikidebia_manage.py")
	arguments = ["--project-root", str(root), *argv[1:]] if direct else ["--root", str(root), *argv]
	python = root / ".venv/bin/python"
	if not entrypoint.is_file() or not python.is_file():
		raise AdapterError("Installed kit or runtime missing")
	output_filter = OutputFilter(root)
	with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
		args = [str(python), "-E", "-s", "-u", str(entrypoint), *arguments]
		options = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
			shell=False, pass_fds=(fd,))
		if emit is None:
			code = subprocess.run(args, **options, check=False).returncode
		else:
			streams = [ProgressiveOutput(stdout, "stdout", output_filter, emit),
				ProgressiveOutput(stderr, "stderr", output_filter, emit)]
			with subprocess.Popen(args, **options) as process:
				while process.poll() is None:
					for stream in streams:
						stream.poll()
					time.sleep(0.25)
				for stream in streams:
					stream.poll(final=True)
				code = process.wait()
		return {"command": command, "returncode": code,
			"stdout": output_tail(stdout, output_filter), "stderr": output_tail(stderr, output_filter)}


def file_hash(path):
	with path.open("rb") as stream:
		return hashlib.file_digest(stream, "sha256").hexdigest()


def regular_file(path):
	info = path.lstat()
	if not stat.S_ISREG(info.st_mode):
		raise AdapterError("Only regular data files are accepted")
	return info


def readable_data_path(root, value, *, relative_only=False):
	path = data_path(root, value, READ_ROOTS, relative_only=relative_only)
	if not within(path.relative_to(root), WORK_ROOTS):
		if any(part.casefold().endswith("config.json") for part in path.relative_to(root).parts):
			raise AdapterError("Private publication configuration")
	return path


def list_files(root, request):
	path = readable_data_path(root, request.get("path"), relative_only=True)
	offset = number(request.get("offset", 0), 0, 10**9)
	limit = number(request.get("limit", 50), 1, MAX_LIST)
	if not path.is_dir():
		raise AdapterError("Data directory not found")
	entries = []
	for child in sorted(path.iterdir(), key=lambda p: p.name):
		try:
			readable_data_path(root, child)
			info = child.lstat()
		except (AdapterError, OSError):
			continue
		if stat.S_ISDIR(info.st_mode):
			entries.append({"name": child.name, "kind": "directory"})
		elif stat.S_ISREG(info.st_mode):
			entries.append({"name": child.name, "kind": "file", "bytes": info.st_size})
	return {"path": path.relative_to(root).as_posix(), "entries": entries[offset:offset+limit],
			"next_offset": offset + limit if offset + limit < len(entries) else None}


def file_version(info):
	return hashlib.sha256(
		f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}".encode("ascii")
	).hexdigest()


def read_file(root, request):
	path = readable_data_path(root, request.get("path"), relative_only=True)
	info = regular_file(path)
	offset = number(request.get("offset", 0), 0, info.st_size)
	limit = number(request.get("limit", MAX_READ), 1, MAX_READ)
	encoding = request.get("encoding", "base64")
	if encoding not in ("base64", "utf-8"):
		raise AdapterError("Unsupported read encoding")
	version = file_version(info)
	with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
		opened = os.fstat(stream.fileno())
		if not stat.S_ISREG(opened.st_mode) or file_version(opened) != version:
			raise AdapterError("File changed; restart the download")
		content_digest = hashlib.file_digest(stream, "sha256").hexdigest()
		download_version = hashlib.sha256(
			f"{version}:{content_digest}".encode("ascii")
		).hexdigest()
		expected = request.get("version")
		if expected is not None and expected != download_version:
			raise AdapterError("File changed; restart the download")
		digest = content_digest if offset == 0 else None
		stream.seek(offset)
		chunk = stream.read(limit)
		if file_version(os.fstat(stream.fileno())) != version or file_version(regular_file(path)) != version:
			raise AdapterError("File changed; restart the download")
	if encoding == "utf-8":
		try:
			text = chunk.decode("utf-8")
		except UnicodeDecodeError as exc:
			if (exc.reason != "unexpected end of data" or exc.end != len(chunk)
					or offset + len(chunk) >= info.st_size or exc.start == 0):
				raise AdapterError("Invalid UTF-8 data, offset or read limit") from exc
			chunk = chunk[:exc.start]
			text = chunk.decode("utf-8")
		content = {"content_text": text}
	else:
		content = {"content_base64": base64.b64encode(chunk).decode("ascii")}
	return {"path": path.relative_to(root).as_posix(), "bytes": info.st_size,
		"sha256": digest, "version": download_version, "offset": offset,
		"next_offset": offset + len(chunk) if offset + len(chunk) < info.st_size else None,
		**content}


def write_target(root, value):
	path = data_path(root, value, WRITE_ROOTS, relative_only=True)
	relative = path.relative_to(root)
	if within(relative, (DETACHED_ROOT,)):
		parts = relative.parts
		if (len(parts) < 4 or not valid_digest(parts[2]) or parts[3:] not in DETACHED_EDITABLE
				or not path.is_file()):
			raise AdapterError("Use an existing detached editable draft or working source registry")
	if within(relative, (".state/editorial-workspaces", ".state/corpus-builds")):
		# A Work has debate/work identifiers; a graph build has a debate ID.
		# Allow its actual editable review paths, not audits or control files.
		parts = relative.parts
		tail = parts[4:] if parts[1] == "editorial-workspaces" else parts[3:]
		if not tail or (tail[0] not in {"reviews", "working-copy"}
				and tail != ("data", "keyword_vocabulary_working.json")):
			raise AdapterError("Use a review, working-copy or working vocabulary path")
	if path.suffix.lower() not in {".json", ".jsonl", ".txt", ".md", ".wiki", ".wikitext", ".zip", ".csv"}:
		raise AdapterError("Unsupported editorial data format")
	return path


def upload_content(request, limit):
	if ("content_text" in request) == ("content_base64" in request):
		raise AdapterError("Supply exactly one content_text or content_base64")
	if "content_text" in request:
		value = request["content_text"]
		if not isinstance(value, str) or len(value) > limit:
			raise AdapterError("Invalid or oversized text upload")
		try:
			content = value.encode("utf-8")
		except UnicodeError as exc:
			raise AdapterError("Invalid UTF-8 text upload") from exc
	else:
		encoded = request["content_base64"]
		if not isinstance(encoded, str) or len(encoded) > ((limit + 2) // 3) * 4:
			raise AdapterError("Invalid or oversized upload")
		try:
			content = base64.b64decode(encoded, validate=True)
		except (ValueError, TypeError) as exc:
			raise AdapterError("Invalid base64 upload") from exc
	if len(content) > limit:
		raise AdapterError("Oversized upload")
	return content


def put_file(root, request):
	path = write_target(root, request.get("path"))
	relative = path.relative_to(root)
	content = upload_content(request, MAX_UPLOAD)
	expected = request.get("expected_sha256")
	if path.exists():
		regular_file(path)
		if not isinstance(expected, str) or expected != file_hash(path):
			raise AdapterError("Existing file changed; provide its current sha256")
	elif expected is not None:
		raise AdapterError("Expected file is absent")
	path.parent.mkdir(parents=True, exist_ok=True)
	with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mcp-", delete=False) as stream:
		temporary = Path(stream.name)
		try:
			stream.write(content)
			stream.flush()
			os.fsync(stream.fileno())
			stream.close()
			os.replace(temporary, path)
		finally:
			temporary.unlink(missing_ok=True)
	return {"path": relative.as_posix(), "bytes": len(content),
			"sha256": hashlib.sha256(content).hexdigest()}


def valid_digest(value):
	return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def upload_directory(root):
	parent = root / "private"
	if not parent.is_dir() or parent.is_symlink() or parent.resolve() != parent:
		raise AdapterError("Private upload storage unavailable")
	directory = parent / "mcp-uploads"
	directory.mkdir(mode=0o700, exist_ok=True)
	info = directory.lstat()
	if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
			or stat.S_IMODE(info.st_mode) != 0o700 or directory.resolve() != directory):
		raise AdapterError("Unsafe upload storage")
	return directory


def private_record(path):
	info = regular_file(path)
	if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
		raise AdapterError("Unsafe upload record")
	return info


def upload_record(path):
	info = path.lstat()
	if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
			or stat.S_IMODE(info.st_mode) != 0o700 or path.resolve() != path):
		raise AdapterError("Unsafe upload session")
	meta = path / "metadata.json"
	if private_record(meta).st_size > 8192:
		raise AdapterError("Invalid upload metadata")
	row = json.loads(meta.read_text(encoding="utf-8"))
	if (not isinstance(row, dict) or row.get("upload_id") != path.name
			or row.get("state") not in {"open", "committed", "aborted"}
			or not valid_digest(row.get("sha256")) or type(row.get("size")) is not int
			or not 0 <= row["size"] <= MAX_ARCHIVE):
		raise AdapterError("Invalid upload metadata")
	return row


def upload_save(path, row):
	with tempfile.NamedTemporaryFile(dir=path, prefix=".metadata-", delete=False) as stream:
		tmp = Path(stream.name)
		try:
			stream.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
			stream.flush()
			os.fsync(stream.fileno())
			stream.close()
			os.replace(tmp, path / "metadata.json")
			dirfd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
			try:
				os.fsync(dirfd)
			finally:
				os.close(dirfd)
		finally:
			tmp.unlink(missing_ok=True)


def check_previous(path, expected):
	if path.exists() or path.is_symlink():
		regular_file(path)
		if not valid_digest(expected) or file_hash(path) != expected:
			raise AdapterError("Existing file changed; provide its current sha256")
	elif expected is not None:
		raise AdapterError("Expected file is absent")


def upload_state(path, row):
	size = row["size"] if row["state"] == "committed" else 0
	if row["state"] == "open":
		size = private_record(path / "data").st_size
		if size > row["size"]:
			raise AdapterError("Upload exceeds declared size")
	return {**row, "received": size}


def sync_upload_dir(path):
	fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
	try:
		os.fsync(fd)
	finally:
		os.close(fd)


def retire_upload(path, row, now):
	"""Expire only private payloads, never the destination or upload identity."""
	data = path / "data"
	info = private_record(data) if data.exists() or data.is_symlink() else None
	expired = False
	if row["state"] == "open":
		if info is None:
			raise AdapterError("Missing open upload data")
		# Byte progress (data mtime), not polling, extends the idle lease.
		last = max(info.st_mtime, private_record(path / "metadata.json").st_mtime)
		if now - last < UPLOAD_IDLE_TTL:
			return row, False, 0
		row = dict(row, state="aborted", expired_at=int(now))
		upload_save(path, row)
		expired = True
	if info is None:
		return row, expired, 0
	data.unlink()
	sync_upload_dir(path)
	return row, expired, info.st_size


def collect_uploads(root, now=None):
	"""Called only while holding project_lock, including by idle maintenance."""
	parent = root / "private"
	if not (parent / "mcp-uploads").exists() and not (parent / "mcp-uploads").is_symlink():
		return {"expired": 0, "reclaimed_bytes": 0, "staging_removed": 0, "skipped": 0}
	directory = upload_directory(root)
	now = time.time() if now is None else now
	counts = {"expired": 0, "reclaimed_bytes": 0, "staging_removed": 0, "skipped": 0}
	for path in directory.iterdir():
		try:
			if re.fullmatch(r"[a-f0-9]{32}", path.name):
				_, expired, size = retire_upload(path, upload_record(path), now)
				counts["expired"] += expired
				counts["reclaimed_bytes"] += size
			elif re.fullmatch(r"\.upload-[a-z0-9_]{8}", path.name):
				info = path.lstat()
				if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
						or stat.S_IMODE(info.st_mode) != 0o700 or path.resolve() != path):
					raise AdapterError("Unsafe staged upload")
				children = []
				for child in path.iterdir():
					if child.name not in {"data", "metadata.json"} and not re.fullmatch(r"\.metadata-[a-z0-9_]{8}", child.name):
						raise AdapterError("Unexpected staged upload file")
					children.append((child, private_record(child)))
				if any(now - item.st_mtime < UPLOAD_IDLE_TTL for item in [info, *(item for _, item in children)]):
					continue
				for child, item in children:
					child.unlink()
					counts["reclaimed_bytes"] += item.st_size
				path.rmdir()
				sync_upload_dir(directory)
				counts["staging_removed"] += 1
		except (AdapterError, OSError, ValueError, TypeError):
			# Unknown or malformed private data is never deleted blindly.
			counts["skipped"] += 1
	return counts


def upload(root, request):
	op = request["operation"]
	upload_id = request.get("upload_id")
	if not isinstance(upload_id, str) or re.fullmatch(r"[a-f0-9]{32}", upload_id) is None:
		raise AdapterError("Invalid upload identifier")
	directory = upload_directory(root)
	session = directory / upload_id
	if op == "file.upload.begin":
		collect_uploads(root)
		target = write_target(root, request.get("path"))
		size = number(request.get("size"), 0, MAX_ARCHIVE)
		digest = request.get("sha256")
		expected = request.get("expected_sha256")
		if not valid_digest(digest) or (expected is not None and not valid_digest(expected)):
			raise AdapterError("Invalid upload digest")
		row = {"upload_id": upload_id, "path": target.relative_to(root).as_posix(),
			"size": size, "sha256": digest, "expected_sha256": expected, "state": "open"}
		if session.exists() or session.is_symlink():
			old = upload_record(session)
			if any(old.get(key) != row[key] for key in row if key != "state"):
				raise AdapterError("Upload identifier conflict")
			return upload_state(session, old)
		check_previous(target, expected)
		active = 0
		for child in directory.iterdir():
			if re.fullmatch(r"[a-f0-9]{32}", child.name):
				active += upload_record(child)["state"] == "open"
		if active >= MAX_ACTIVE_UPLOADS:
			raise AdapterError("Too many active uploads")
		if shutil.disk_usage(directory).free < size + 16 * 1024 * 1024:
			raise AdapterError("Insufficient upload storage")
		stage = Path(tempfile.mkdtemp(prefix=".upload-", dir=directory))
		try:
			fd = os.open(stage / "data", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
			os.close(fd)
			upload_save(stage, row)
			os.rename(stage, session)
			dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
			try:
				os.fsync(dirfd)
			finally:
				os.close(dirfd)
		finally:
			if stage.exists():
				shutil.rmtree(stage)
		return upload_state(session, row)
	row, _, _ = retire_upload(session, upload_record(session), time.time())
	target = write_target(root, row["path"])
	if op == "file.upload.status":
		return upload_state(session, row)
	if op == "file.upload.abort":
		if row["state"] == "committed":
			raise AdapterError("Committed upload cannot be aborted")
		if row["state"] == "open":
			row["state"] = "aborted"
			upload_save(session, row)
		(session / "data").unlink(missing_ok=True)
		return upload_state(session, row)
	if row["state"] != "open":
		if op == "file.upload.commit" and row["state"] == "committed":
			# Cleanup is safe even if a crash happened after persisting committed.
			(session / "data").unlink(missing_ok=True)
			return upload_state(session, row)
		raise AdapterError("Upload is not open")
	data = session / "data"
	current = private_record(data).st_size
	if current > row["size"]:
		raise AdapterError("Invalid upload size")
	if op == "file.upload.append":
		offset = number(request.get("offset"), 0, current)
		chunk = upload_content(request, MAX_CHUNK)
		if not chunk or len(chunk) > MAX_CHUNK or offset + len(chunk) > row["size"]:
			raise AdapterError("Invalid chunk size")
		with os.fdopen(os.open(data, os.O_RDWR | os.O_NOFOLLOW), "r+b") as stream:
			stream.seek(offset)
			prefix = stream.read(min(len(chunk), current - offset))
			if prefix != chunk[:len(prefix)]:
				raise AdapterError("Upload chunk conflicts with stored data")
			# Same chunk, including a prefix persisted before interruption, is safe to retry.
			if len(prefix) < len(chunk):
				stream.seek(current)
				stream.write(chunk[len(prefix):])
				stream.flush()
				os.fsync(stream.fileno())
		return upload_state(session, row)
	if op != "file.upload.commit":
		raise AdapterError("Unknown upload operation")
	if current != row["size"] or file_hash(data) != row["sha256"]:
		raise AdapterError("Upload size or sha256 mismatch")
	# A lost response after atomic replacement is not a second file write.
	if not (target.is_file() and not target.is_symlink() and file_hash(target) == row["sha256"]):
		check_previous(target, row["expected_sha256"])
		target.parent.mkdir(parents=True, exist_ok=True)
		if shutil.disk_usage(target.parent).free < row["size"] + 16 * 1024 * 1024:
			raise AdapterError("Insufficient destination storage")
		with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".mcp-", delete=False) as stream:
			temp = Path(stream.name)
			try:
				with data.open("rb") as source:
					shutil.copyfileobj(source, stream, length=1024 * 1024)
				stream.flush()
				os.fsync(stream.fileno())
				stream.close()
				check_previous(target, row["expected_sha256"])
				os.replace(temp, target)
				dirfd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
				try:
					os.fsync(dirfd)
				finally:
					os.close(dirfd)
			finally:
				temp.unlink(missing_ok=True)
	row["state"] = "committed"
	upload_save(session, row)
	data.unlink()
	return upload_state(session, row)


def handle(root, parser, request, emit=None, lock_fd=None):
	if not isinstance(request, dict):
		raise AdapterError("A JSON request object is required")
	op = request.get("operation")
	schemas = {
		"catalog": {"operation"}, "command.help": {"operation", "command"},
		"command.run": {"operation", "argv"},
		"file.list": {"operation", "path", "offset", "limit"},
		"file.read": {"operation", "path", "offset", "limit", "version", "encoding"},
		"file.put": {"operation", "path", "content_base64", "content_text", "expected_sha256"},
		"file.upload.begin": {"operation", "upload_id", "path", "size", "sha256", "expected_sha256"},
		"file.upload.append": {"operation", "upload_id", "offset", "content_base64", "content_text"},
		"file.upload.status": {"operation", "upload_id"},
		"file.upload.commit": {"operation", "upload_id"},
		"file.upload.abort": {"operation", "upload_id"},
		"file.upload.gc": {"operation"},
	}
	# Internal optional worker hook, never part of the public operation list.
	if op == "maintenance" and set(request) == {"operation"}:
		with project_lock(root, lock_fd):
			return collect_uploads(root)
	if not isinstance(op, str) or op not in schemas or set(request) - schemas[op]:
		raise AdapterError("Unknown operation or request field")
	if op == "catalog":
		commands = exposed(parser, root)
		return {"version": 1, "scope": SCOPE, "commands": commands,
				"entrypoints": {name: "script" if direct_entrypoint(root, name) else "cli" for name in commands},
				"operations": sorted(schemas), "read_roots": list(READ_ROOTS),
				"write_roots": list(WRITE_ROOTS), "max_upload_bytes": MAX_UPLOAD,
				"max_chunk_bytes": MAX_CHUNK, "max_archive_bytes": MAX_ARCHIVE,
				"max_read_bytes": MAX_READ, "text_encoding": "utf-8",
				"upload_idle_ttl_seconds": UPLOAD_IDLE_TTL, "idle_maintenance": True,
				"inherited_project_lock": True}
	if op == "command.help":
		command = request.get("command")
		if not isinstance(command, str) or command not in exposed(parser, root):
			raise AdapterError("Command not exposed")
		return {"command": command, "help": selected_parser(root, parser, command).format_help()}
	with project_lock(root, lock_fd) as fd:
		if op == "command.run":
			return run_command(root, parser, request.get("argv"), fd, emit=emit)
		if op == "file.list":
			return list_files(root, request)
		if op == "file.read":
			return read_file(root, request)
		if op == "file.upload.gc":
			return collect_uploads(root)
		if op.startswith("file.upload."):
			return upload(root, request)
		return put_file(root, request)


def inherited_lock_option(cli_fd):
	# A private launcher environment works with old adapters (they ignore it)
	# and new adapters (they adopt the descriptor) during catalog discovery.
	value = os.environ.pop("WIKIDEBIA_MCP_PROJECT_LOCK_FD", None)
	if value is None:
		return cli_fd
	if not re.fullmatch(r"[0-9]{1,10}", value):
		raise AdapterError("Invalid inherited deployment lock")
	fd = int(value)
	if cli_fd is not None and cli_fd != fd:
		raise AdapterError("Conflicting inherited deployment locks")
	return fd


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--stream", action="store_true")
	# Local process argument only; the JSON request cannot select a descriptor.
	parser.add_argument("--project-lock-fd", type=int, help=argparse.SUPPRESS)
	options = parser.parse_args()
	def emit(value):
		print(json.dumps(value, ensure_ascii=False), flush=True)
	def finish(value):
		emit({"event": "result", "envelope": value} if options.stream else value)
	if os.geteuid() == 0:
		finish({"ok": False, "error": "Run as the existing project owner, not root"})
		return 2
	root = Path(__file__).resolve().parents[1]
	try:
		request_bytes = sys.stdin.buffer.read(MAX_REQUEST + 1)
		if len(request_bytes) > MAX_REQUEST:
			raise AdapterError("Request too large")
		request = json.loads(request_bytes)
		with project_lock(root, inherited_lock_option(options.project_lock_fd)) as fd:
			sys.path.insert(0, str(root / "kit/scripts"))
			from wikidebia_manage import build_parser
			result = handle(root, build_parser(), request, emit=emit if options.stream else None, lock_fd=fd)
	except AdapterError as exc:
		finish({"ok": False, "error": str(exc)})
		return 2
	except (OSError, ImportError, ValueError, UnicodeError, KeyError, TypeError) as exc:
		# Never echo arbitrary input or an environment-dependent exception.
		finish({"ok": False, "error": type(exc).__name__})
		return 2
	finish({"ok": True, "result": result})
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
