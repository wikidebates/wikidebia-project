#!/usr/bin/env python3
"""Réveille le worker de déploiement Farm déjà installé, sans choisir de cible.

La cible reste exclusivement celle de la requête GitHub data-only validée par
le worker de déploiement. Cette commande vérifie l'identité exacte des deux
scripts installés, rétablit uniquement leur entrée cron dédiée puis exécute
une passe du worker. Elle n'accepte ni SHA, ni commande, ni chemin serveur.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import stat
import subprocess


ROOT = Path("/home/users/webmaster/files/wikidebates-deploy-requests")
WORKER = ROOT / "deployment-mailbox.py"
SCHEDULE = ROOT / "schedule.py"
EXPECTED_BLOBS = {
	WORKER.name: "06bd051cf17fd1d32eacf3da7158dfff8265d5e4",
	SCHEDULE.name: "037168b5ce7c29e03d5bc0a97533e3d952522577",
}
LIMITS = {
	WORKER.name: 64 * 1024,
	SCHEDULE.name: 16 * 1024,
}


class DeploymentMailboxWakeError(RuntimeError):
	pass


def _need(condition, reason):
	if not condition:
		raise DeploymentMailboxWakeError(reason)


def _private_directory(path):
	info = path.lstat()
	_need(stat.S_ISDIR(info.st_mode), "deployment_mailbox_root_not_directory")
	_need(info.st_uid == os.geteuid(), "deployment_mailbox_root_wrong_owner")
	_need(stat.S_IMODE(info.st_mode) == 0o700, "deployment_mailbox_root_wrong_mode")
	_need(path.resolve() == path, "deployment_mailbox_root_not_canonical")


def _git_blob(path, limit):
	info = path.lstat()
	_need(stat.S_ISREG(info.st_mode), "deployment_mailbox_script_not_regular")
	_need(info.st_uid == os.geteuid(), "deployment_mailbox_script_wrong_owner")
	_need(stat.S_IMODE(info.st_mode) == 0o600, "deployment_mailbox_script_wrong_mode")
	_need(info.st_nlink == 1, "deployment_mailbox_script_linked")
	_need(0 < info.st_size <= limit, "deployment_mailbox_script_size")
	body = path.read_bytes()
	_need(len(body) == info.st_size, "deployment_mailbox_script_changed")
	header = b"blob " + str(len(body)).encode("ascii") + b"\0"
	return hashlib.sha1(header + body).hexdigest()


def _verify_installed_scripts():
	_private_directory(ROOT)
	for path in (WORKER, SCHEDULE):
		_need(_git_blob(path, LIMITS[path.name]) == EXPECTED_BLOBS[path.name],
			"deployment_mailbox_script_identity")


def _run(argv, timeout=None):
	result = subprocess.run(
		argv,
		cwd=ROOT,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.PIPE,
		stderr=subprocess.DEVNULL,
		text=True,
		timeout=timeout,
		check=False,
	)
	_need(result.returncode == 0, "deployment_mailbox_command_failed")
	return result.stdout


def build_parser():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--project-root", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
	return parser


def main(argv=None):
	args = build_parser().parse_args(argv)
	try:
		_need(os.geteuid() != 0, "deployment_mailbox_root_execution_refused")
		_need(pwd.getpwuid(os.geteuid()).pw_name == "webmaster", "deployment_mailbox_wrong_account")
		_need(args.project_root.resolve().is_dir(), "project_root_unavailable")
		_verify_installed_scripts()
		schedule = _run(["/usr/bin/python3", "-B", str(SCHEDULE), "install"], timeout=15)
		_need("DEPLOY_MAILBOX_CRON=ENABLED" in schedule, "deployment_mailbox_schedule_not_enabled")
		_need("OTHER_CRON_ENTRIES_UNCHANGED=yes" in schedule, "deployment_mailbox_cron_not_preserved")
		_verify_installed_scripts()
		_run(["/usr/bin/python3", "-B", str(WORKER)])
		_verify_installed_scripts()
	except (DeploymentMailboxWakeError, OSError, ValueError, KeyError, TypeError,
			subprocess.SubprocessError) as exc:
		reason = str(exc) if isinstance(exc, DeploymentMailboxWakeError) else type(exc).__name__
		print(json.dumps({"status": "blocked", "reason": reason}, sort_keys=True))
		return 1
	print(json.dumps({
		"status": "invoked",
		"scheduler": "enabled",
		"target_selection": "external_data_only_request",
		"server_command_surface": "fixed",
	}, sort_keys=True))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
