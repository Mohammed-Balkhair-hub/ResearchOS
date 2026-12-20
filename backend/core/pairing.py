"""Pairing other devices (an iPad, a second laptop) over the local network.

The computer running ResearchOS shows a one-time code, also as a QR code. A device presents the
code once and receives its own random token; from then on that token is its identity.

  * The code is short-lived (ten minutes), works once and is then replaced, so a code glimpsed on a
    screen or left in a browser history cannot be reused.
  * Every device has its own token, stored here only as a SHA-256 hash, and can be revoked on its
    own without disturbing the others.
  * Wrong codes are rate-limited per client address, with a lockout after repeated failures.
  * Only the computer itself (loopback) can see the code, list devices or revoke them.

Traffic on the local network is plain HTTP, so this protects against other people on the network
using the app, not against someone who can already read the network's traffic.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from . import config

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: codes are read off a screen and typed
CODE_LENGTH = 8
CODE_TTL = 600  # seconds
MAX_DEVICES = 12
_SEEN_INTERVAL = 300  # seconds between last_seen writes for one device

_lock = threading.RLock()
_code: str = ""
_code_expires: float = 0.0
_failures: dict[str, tuple[int, float]] = {}  # client address → (consecutive failures, locked until)
_seen_written: dict[str, float] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def display(code: str) -> str:
    return f"{code[:4]}-{code[4:]}" if len(code) == CODE_LENGTH else code


def current_code(refresh: bool = False) -> tuple[str, str]:
    """The active one-time code and its expiry (ISO). Issues a new one when missing, expired or asked."""
    global _code, _code_expires
    with _lock:
        if refresh or not _code or time.time() >= _code_expires:
            _code = "".join(secrets.choice(_ALPHABET) for _ in range(CODE_LENGTH))
            _code_expires = time.time() + CODE_TTL
        expires = datetime.now(timezone.utc) + timedelta(seconds=max(0.0, _code_expires - time.time()))
        return _code, expires.strftime("%Y-%m-%dT%H:%M:%SZ")


class PairingError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def pair(code: str, device_name: str, client: str) -> str:
    """Exchange a one-time code for a new device token. Raises PairingError (401 / 429)."""
    global _code, _code_expires
    with _lock:
        fails, locked_until = _failures.get(client, (0, 0.0))
        if time.time() < locked_until:
            raise PairingError(429, f"Too many attempts. Try again in {int(locked_until - time.time()) + 1} seconds.")
        given = normalize(code)
        valid = bool(_code) and time.time() < _code_expires and hmac.compare_digest(given, _code)
        if not valid:
            fails += 1
            # Three free tries, then exponentially longer pauses: guessing 32^8 codes is hopeless.
            _failures[client] = (fails, time.time() + min(900, 2 ** fails) if fails >= 3 else 0.0)
            raise PairingError(401, "That code is wrong or has expired. Use the code currently shown on the computer.")
        _failures.pop(client, None)
        _code, _code_expires = "", 0.0  # single use: the next device needs a fresh code

        token = secrets.token_urlsafe(32)
        devices = list(config.load_settings().devices)
        name = " ".join((device_name or "").split())[:40] or "Device"
        devices.append({"id": "d" + secrets.token_hex(5), "name": name, "token_hash": _hash(token),
                        "created_at": _now_iso(), "last_seen": None})
        config.set_devices(devices[-MAX_DEVICES:])
        return token


def token_valid(token: str) -> bool:
    """True when `token` belongs to a paired device. Also records, sparingly, that it was seen."""
    if not token:
        return False
    digest = _hash(token)
    devices = config.load_settings().devices
    for device in devices:
        if hmac.compare_digest(device.get("token_hash", ""), digest):
            now = time.time()
            with _lock:
                if now - _seen_written.get(device["id"], 0.0) > _SEEN_INTERVAL:
                    _seen_written[device["id"]] = now
                    config.set_devices([{**d, "last_seen": _now_iso()} if d["id"] == device["id"] else d for d in devices])
            return True
    return False


def devices() -> list[dict]:
    """Paired devices without their secrets, newest first."""
    listed = [{"id": d["id"], "name": d["name"], "created_at": d["created_at"], "last_seen": d.get("last_seen")}
              for d in config.load_settings().devices]
    return list(reversed(listed))


def revoke(device_id: str) -> bool:
    current = config.load_settings().devices
    kept = [d for d in current if d["id"] != device_id]
    if len(kept) == len(current):
        return False
    config.set_devices(kept)
    return True


def qr_svg(url: str) -> str:
    """SVG markup of a QR code for `url`; '' if the QR library is unavailable."""
    try:
        import segno

        return segno.make(url, error="m").svg_inline(scale=6, border=2, dark="#102A3A", light="#ffffff")
    except Exception:
        return ""


def info(urls: list[str], refresh: bool = False) -> dict:
    code, expires = current_code(refresh)
    link = f"{urls[0]}/?pair={code}" if urls else ""
    return {"code": display(code), "expires_at": expires, "urls": urls, "qr_svg": qr_svg(link) if link else "", "devices": devices()}


def reset_for_tests() -> None:
    global _code, _code_expires
    with _lock:
        _code, _code_expires = "", 0.0
        _failures.clear()
        _seen_written.clear()
