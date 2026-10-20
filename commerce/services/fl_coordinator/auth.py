"""Seller bearer tokens for one variant's coordinator (AUTH_FILE). Only work-factor hashes are stored.

    python -m commerce.services.fl_coordinator.auth issue --auth-file <AUTH_FILE> --seller <seller_id>
    python -m commerce.services.fl_coordinator.auth revoke --auth-file <AUTH_FILE> --seller <seller_id>

A token is `<seller_id>.<secret>`, so the seller is read from the token and matched
against the request body (interfaces.md §6). The file keeps a scrypt hash per seller
and never the token; `issue` prints the token once and replaces any earlier one.
A verified token is remembered in memory by its SHA-256 so that every request does
not pay the scrypt cost; nothing about tokens is written anywhere else.

The central catalog uses the same format in its own file (D0033): there each seller may
also have a home link, set by the operator with `issue --home-url` or `link`, never by the
seller's snapshot, so a seller's link cannot be turned into another seller's address.

    python -m commerce.services.fl_coordinator.auth issue --auth-file <file> --seller <id> --home-url <url>
    python -m commerce.services.fl_coordinator.auth link --auth-file <file> --seller <id> --home-url <url>
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

from commerce.packages.contracts import ids
from commerce.services.fl_coordinator.round_core import SAFE_ID, atomic_write

KDF = {"name": "scrypt", "n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
HOME_URL_MAX = 2048


def check_home_url(url: str) -> str:
    """A plain http(s) address with a host and no credentials or fragment (D0033)."""
    parts = urlsplit(url) if isinstance(url, str) else None
    if (parts is None or parts.scheme not in ("http", "https") or not parts.hostname or parts.username
            or parts.password or parts.fragment or len(url) > HOME_URL_MAX or any(c.isspace() for c in url)):
        raise ValueError("home link must be a plain http(s) address")
    return url


def _derive(secret: str, salt: bytes, kdf: dict) -> bytes:
    if kdf.get("name") != "scrypt":
        raise ValueError("unsupported kdf")
    return hashlib.scrypt(secret.encode("utf-8"), salt=salt, n=kdf["n"], r=kdf["r"], p=kdf["p"],
                          dklen=kdf["dklen"], maxmem=64 * 1024 * 1024)


def _read(path: Path) -> dict:
    return json.loads(path.read_bytes()) if path.exists() else {"kdf": dict(KDF), "sellers": {}}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, ids.canonical_json(data))
    if os.name == "posix":
        os.chmod(path, 0o600)


def issue(path: Path | str, seller_id: str, home_url: str | None = None) -> str:
    """Create or rotate the token of `seller_id`; return it. Only its hash is stored.

    `home_url` (central registry, D0033) is kept with the hash; a rotation without one keeps
    the link the seller already had."""
    if not SAFE_ID.fullmatch(seller_id):
        raise ValueError("unsafe seller id")
    if home_url is not None:
        check_home_url(home_url)
    path = Path(path)
    data = _read(path)
    secret = secrets.token_urlsafe(32)  # no "." in the alphabet
    salt = secrets.token_bytes(16)
    entry = {"salt": salt.hex(), "hash": _derive(secret, salt, data["kdf"]).hex()}
    link = home_url if home_url is not None else data["sellers"].get(seller_id, {}).get("home_url")
    if link is not None:
        entry["home_url"] = link
    data["sellers"][seller_id] = entry
    _write(path, data)
    return "%s.%s" % (seller_id, secret)


def set_home_url(path: Path | str, seller_id: str, home_url: str) -> bool:
    """The operator changes a registered seller's home link (D0033); False if not registered."""
    check_home_url(home_url)
    path = Path(path)
    data = _read(path)
    if seller_id not in data["sellers"]:
        return False
    data["sellers"][seller_id]["home_url"] = home_url
    _write(path, data)
    return True


def revoke(path: Path | str, seller_id: str) -> bool:
    path = Path(path)
    data = _read(path)
    removed = data["sellers"].pop(seller_id, None) is not None
    if removed:
        _write(path, data)
    return removed


class SellerAuth:
    """Resolve an Authorization header to a seller id, or None. Loaded once at coordinator start."""

    def __init__(self, path: Path | str):
        data = _read(Path(path))
        self._kdf = data["kdf"]
        self._sellers = {seller: (bytes.fromhex(entry["salt"]), bytes.fromhex(entry["hash"]))
                         for seller, entry in data["sellers"].items()}
        self._links = {seller: entry["home_url"] for seller, entry in data["sellers"].items() if "home_url" in entry}
        self._verified: dict[bytes, str] = {}

    def home_url(self, seller_id: str) -> str | None:
        """The home link the operator registered for this seller (central registry, D0033)."""
        return self._links.get(seller_id)

    def home_urls(self) -> dict[str, str]:
        return dict(self._links)

    def seller_for(self, authorization: str | None) -> str | None:
        if not authorization:
            return None
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or " " in token.strip():
            return None
        token = token.strip()
        seller_id, dot, secret = token.rpartition(".")
        if not dot or not secret or not SAFE_ID.fullmatch(seller_id) or seller_id not in self._sellers:
            return None
        fingerprint = hashlib.sha256(token.encode("utf-8")).digest()
        if self._verified.get(fingerprint) == seller_id:
            return seller_id
        salt, expected = self._sellers[seller_id]
        if not hmac.compare_digest(_derive(secret, salt, self._kdf), expected):
            return None
        if len(self._verified) < 1024:
            self._verified[fingerprint] = seller_id
        return seller_id


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Issue or revoke a seller token (a coordinator's AUTH_FILE or the "
                                                 "central registry, D0033), or set a seller's home link")
    parser.add_argument("action", choices=("issue", "revoke", "link"))
    parser.add_argument("--auth-file", required=True, help="AUTH_FILE (a file, not a directory)")
    parser.add_argument("--seller", required=True)
    parser.add_argument("--home-url", help="central registry only: the seller's home link (issue, link)")
    args = parser.parse_args(argv)
    if Path(args.auth_file).is_dir():
        print("AUTH_FILE must be a file", file=sys.stderr)
        return 1
    try:
        if args.action == "issue":
            print(issue(args.auth_file, args.seller, args.home_url))  # shown once; give it to that seller only
            return 0
        if args.action == "link":
            if not args.home_url:
                print("link needs --home-url", file=sys.stderr)
                return 1
            return 0 if set_home_url(args.auth_file, args.seller, args.home_url) else 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0 if revoke(args.auth_file, args.seller) else 1


if __name__ == "__main__":
    raise SystemExit(main())
