"""Offline checks for reviewed AI-translation citation metadata.

This contract is mirrored in the kit and the independent validator. It never
fetches a document or claims that an editorial attestation proves its identity.
The list of known English forms is deliberately not a geographic database.
"""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Mapping
from urllib.parse import urlsplit


PLACE_POLICY = "reviewed_same_publication_place_v1"

# Do not guess an exonym for ambiguous names (e.g. Vienne in France vs Austria).
FR_PLACES_EXPECTED_EN = {
    "Londres": "London", "Bruxelles": "Brussels", "Genève": "Geneva",
    "Copenhague": "Copenhagen", "La Haye": "The Hague",
    "Anvers": "Antwerp", "Bruges": "Bruges", "Gand": "Ghent",
    "Cologne": "Cologne", "Munich": "Munich", "Francfort-sur-le-Main": "Frankfurt am Main",
    "Nuremberg": "Nuremberg", "Prague": "Prague",
    "Varsovie": "Warsaw", "Cracovie": "Krakow", "Moscou": "Moscow",
    "Saint-Pétersbourg": "Saint Petersburg", "Athènes": "Athens",
    "Lisbonne": "Lisbon", "Florence": "Florence", "Venise": "Venice",
    "Naples": "Naples", "Turin": "Turin", "Milan": "Milan", "Gênes": "Genoa",
    "Bâle": "Basel", "Berne": "Bern", "Zurich": "Zurich",
    "Édimbourg": "Edinburgh", "Dublin": "Dublin", "Le Caire": "Cairo",
    "Pékin": "Beijing", "Tokyo": "Tokyo",
    "Paris": "Paris", "Rome": "Rome", "Berlin": "Berlin", "Madrid": "Madrid",
    "New York": "New York", "Amsterdam": "Amsterdam",
}


def _fold(value: str) -> str:
    return unicodedata.normalize("NFC", " ".join(value.split())).casefold()


def expected_place(source: str) -> str | None:
    return next((target for name, target in FR_PLACES_EXPECTED_EN.items()
                 if _fold(name) == _fold(source)), None)


def validate_place(source: str, target: str, note: str = "") -> None:
    """Require a reviewed equivalent; never infer a new place or edition."""
    if not source:
        if target:
            raise ValueError("Un lieu d’édition anglais a été inventé")
        return
    if not target or re.search(r"[\r\n<>{}|\[\]]", target):
        raise ValueError("Lieu d’édition anglais absent ou invalide")
    expected = expected_place(source)
    if expected is not None and target != expected:
        raise ValueError(f"Le lieu d’édition {source} doit être localisé sous la forme {expected}")
    if expected is None and target != source and len(note.strip()) < 24:
        raise ValueError("Le lieu d’édition modifié hors lexique exige une note d’équivalence documentée")


def _public_http_url(value: str) -> bool:
    if not value or re.search(r"[\s\x00-\x1f\x7f<>{}|\\]", value):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if (parts.scheme.lower() not in {"http", "https"} or not host
                or parts.username is not None or parts.password is not None
                or parts.port == 0):
            return False
        name = host.rstrip(".").lower()
        try:
            return ipaddress.ip_address(name).is_global
        except ValueError:
            return "." in name and not name.endswith((".local", ".localhost", ".internal"))
    except ValueError:
        return False


def validate_link_override(item: Mapping, source_value: str) -> dict:
    """Validate a review record, including its literal source and target.

    Local-file identity is an editorial claim supported by recorded evidence;
    the offline check cannot establish that the external document was visited.
    """
    if not isinstance(item, Mapping):
        raise ValueError("Surcharge documentaire invalide")
    if (item.get("source_name") != "lien" or item.get("output_name") != "link"
            or item.get("source_value") != source_value or not isinstance(source_value, str)):
        raise ValueError("Provenance ou paramètre documentaire invalide")
    target = item.get("translated_value")
    reason = item.get("reason")
    if not isinstance(target, str) or not isinstance(reason, str) or len(reason.strip()) < 20:
        raise ValueError("Justification de surcharge invalide")
    if not _public_http_url(target):
        raise ValueError("La cible documentaire doit être une URL HTTP/HTTPS publique valide")
    archive = re.fullmatch(r"https?://archive\.is/[^/]+/(https?://.+)", source_value, re.I)
    if archive:
        if target != archive.group(1) or item.get("policy") not in (None, "archive_wrapper_original_url"):
            raise ValueError("La surcharge doit reprendre exactement l’URL originale incluse dans archive.is")
        policy = "archive_wrapper_original_url"
        evidence = {}
    elif source_value.casefold().startswith("file://"):
        if (item.get("policy") not in (None, "verified_local_file_replacement")
                or item.get("verification_url") != target
                or item.get("same_resource_verified") is not True):
            raise ValueError("Le lien local exige une URL vérifiée du même document")
        method = item.get("verification_method")
        note = item.get("verification_note")
        if not isinstance(note, str) or len(note.strip()) < 40:
            raise ValueError("La vérification du même document exige une note documentaire précise")
        evidence = {"verification_url": target, "same_resource_verified": True,
                    "verification_method": method, "verification_note": note.strip()}
        if method == "identical_file_sha256":
            source_sha, target_sha = item.get("source_file_sha256"), item.get("target_file_sha256")
            if (not isinstance(source_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha)
                    or source_sha != target_sha):
                raise ValueError("Les empreintes des deux documents doivent être identiques")
            evidence.update(source_file_sha256=source_sha, target_file_sha256=target_sha)
        elif method == "bibliographic_match":
            for key in ("matched_document_title", "matched_document_detail"):
                value = item.get(key)
                if not isinstance(value, str) or len(value.strip()) < 3:
                    raise ValueError("Identifier le titre et un autre repère bibliographique du même document")
                evidence[key] = value.strip()
        else:
            raise ValueError("Méthode de vérification documentaire inconnue")
        policy = "verified_local_file_replacement"
    else:
        raise ValueError("Surcharge autorisée seulement pour archive.is ou un fichier local vérifié")
    return {"source_name": "lien", "output_name": "link", "source_value": source_value,
            "translated_value": target, "reason": reason.strip(), "policy": policy, **evidence}
