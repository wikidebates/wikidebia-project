#!/usr/bin/env python3
"""Réconcilier uniquement un ancien échec terminal de la deployment mailbox.

Cette commande ne sélectionne, ne prépare et ne déploie aucune release.
Elle délègue seulement au worker de production déjà installé son mode
`--reconcile-blocked`, après vérification locale bornée de l'état terminal.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys

MAILBOX = Path("/home/users/webmaster/files/wikidebates-deploy-requests")
WORKER = MAILBOX / "deployment-mailbox.py"
STATUS = MAILBOX / "status.json"
FARM = Path("/home/users/webmaster/www/farm.wikidebates.org/w")
CORE = FARM / "extensions/Wikidebates"
PENDING = Path("/home/users/webmaster/files/wikidebates-updates/pending.json")
CI_INCIDENT_REQUEST = "17bd0f97efd3e8a26ddeead2c8024e2b065cf345"
CI_WORKER_BLOB = "5a4e3a3e301750b388906f5fd32f78e33d03a6eb"
SHA = re.compile(r"[a-f0-9]{40}\Z")


class ReconcileError(RuntimeError):
	pass


def require(ok: bool, message: str) -> None:
	if not ok:
		raise ReconcileError(message)


def private_dir(path: Path) -> None:
	info = path.lstat()
	require(stat.S_ISDIR(info.st_mode), "Répertoire de déploiement invalide")
	require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
		"Permissions du répertoire de déploiement invalides")
	require(path.resolve() == path, "Répertoire de déploiement non canonique")


def private_file(path: Path, limit: int) -> bytes:
	info = path.lstat()
	require(stat.S_ISREG(info.st_mode) and not path.is_symlink(),
		"Fichier de déploiement invalide")
	require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600
		and info.st_nlink == 1 and 0 < info.st_size <= limit,
		"Permissions du fichier de déploiement invalides")
	body = path.read_bytes()
	require(len(body) == info.st_size, "Fichier de déploiement modifié pendant la lecture")
	return body


def git_head(path: Path) -> str:
	value = subprocess.check_output(
		["/usr/bin/git", "-C", str(path), "rev-parse", "HEAD"],
		stdin=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
		timeout=10,
		text=True,
	).strip()
	require(SHA.fullmatch(value) is not None, "Révision Git installée invalide")
	return value


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--project-root", type=Path, default=Path.cwd())
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	# Le project-root est injecté par l'adaptateur MCP et n'accorde aucun accès
	# supplémentaire : cette commande n'accepte ni chemin ni SHA du client.
	require(args.project_root.resolve() == Path.cwd().resolve(),
		"Racine de projet inattendue")
	require(os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name == "webmaster",
		"Compte d'exécution inattendu")
	private_dir(MAILBOX)
	worker = private_file(WORKER, 256 * 1024)
	# Vérifier la présence de l'interface bornée attendue sans importer ni exécuter
	# le worker dans notre processus.
	require(b"--reconcile-blocked" in worker and b"reconcile_blocked" in worker,
		"Worker de déploiement incompatible")
	status = json.loads(private_file(STATUS, 8192))
	require(type(status) is dict and status.get("schema") == 1
		and status.get("state") == "blocked"
		and isinstance(status.get("request_sha"), str)
		and SHA.fullmatch(status["request_sha"]) is not None,
		"Aucun échec terminal réconciliable")
	mode, marker = "--reconcile-blocked", "DEPLOY_MAILBOX_RECONCILED=PASS"
	if status.get("reason") == "ci_required_not_green":
		require(status["request_sha"] == CI_INCIDENT_REQUEST
			and hashlib.sha1(b"blob " + str(len(worker)).encode("ascii") + b"\0" + worker).hexdigest() == CI_WORKER_BLOB,
			"Aucun échec terminal réconciliable")
		mode, marker = "--reconcile-ci-incident", "DEPLOY_MAILBOX_CI_RECONCILED=PASS"
	else:
		require(status.get("reason") == "updater_not_complete", "Aucun échec terminal réconciliable")
	require(not os.path.lexists(PENDING), "Une mise à jour MediaWiki est déjà en cours")
	farm = git_head(FARM)
	core = git_head(CORE)
	# Le worker refait lui-même toutes les vérifications de provenance, de pins,
	# d'ascendance, de propreté, de verrou et du reçu original.
	result = subprocess.run(
		["/usr/bin/python3", "-B", str(WORKER), mode,
			status["request_sha"], farm, core],
		cwd=FARM,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.PIPE,
		stderr=subprocess.STDOUT,
		timeout=90,
		check=False,
		text=True,
	)
	require(result.returncode == 0 and marker in result.stdout.splitlines(),
		"La réconciliation du worker a été refusée")
	print(json.dumps({
		"status": "reconciled",
		"request_sha": status["request_sha"],
		"farm": farm,
		"core": core,
		"deployment_started": False,
	}, sort_keys=True))
	return 0


if __name__ == "__main__":
	try:
		raise SystemExit(main())
	except (OSError, ValueError, KeyError, subprocess.SubprocessError, ReconcileError) as exc:
		print("Réconciliation du déploiement refusée : " + str(exc), file=sys.stderr)
		raise SystemExit(2)
