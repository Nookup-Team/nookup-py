"""End-to-end encryption of calls. Nookup only relays bytes it cannot read."""
from __future__ import annotations

import base64
import os
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


class Crypto:
    def __init__(self, slot: int):
        self.slot = slot
        self._secret = ec.generate_private_key(ec.SECP256R1())
        self._public = self._secret.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self._pairs: dict[int, AESGCM] = {}
        self._pubs: dict[int, bytes] = {}
        self._keys: dict[int, dict[int, AESGCM]] = {}
        self._epoch = 0
        self._renew()

    def _renew(self) -> None:
        self._epoch, self._counter, self._key = (self._epoch + 1) & 255, 0, os.urandom(32)
        self._cipher = AESGCM(self._key)

    def announce(self, to: int) -> dict[str, Any]:
        """Our public key, for one participant."""
        return {"t": "e2ee", "to": to, "k": "pub", "pub": _b64(self._public)}

    def _share(self, to: int) -> dict[str, Any]:
        iv = os.urandom(12)
        ct = self._pairs[to].encrypt(iv, self._key, bytes([self.slot, to, self._epoch]))
        return {"t": "e2ee", "to": to, "k": "sk", "epoch": self._epoch, "iv": _b64(iv), "ct": _b64(ct)}

    def receive(self, m: dict[str, Any]) -> dict[str, Any] | None:
        """Reads a key message. Returns the answer to send, if any."""
        try:
            return self._receive(m)
        except (KeyError, TypeError, ValueError, InvalidTag):
            return None  # Written by another participant: anything can be wrong in it.

    def _receive(self, m: dict[str, Any]) -> dict[str, Any] | None:
        sender = m["from"]
        if not isinstance(sender, int) or not 0 <= sender <= 255 or sender == self.slot:
            return None
        if m["k"] == "pub":
            raw = base64.b64decode(m["pub"], validate=True)
            if len(raw) != 65 or self._pubs.get(sender) == raw:
                return None
            shared = self._secret.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw))
            salt = bytes([min(self.slot, sender), max(self.slot, sender)])
            pair = AESGCM(HKDF(hashes.SHA256(), 32, salt, b"nookup-call-e2ee-v1").derive(shared))
            self._pubs[sender], self._pairs[sender] = raw, pair
            self._keys.pop(sender, None)
            return self._share(sender)
        if m["k"] == "sk":
            epoch, iv = int(m["epoch"]) & 255, base64.b64decode(m["iv"], validate=True)
            if len(iv) != 12:
                return None
            raw = self._pairs[sender].decrypt(iv, base64.b64decode(m["ct"], validate=True), bytes([sender, self.slot, epoch]))
            if len(raw) != 32:
                return None
            keys = self._keys.setdefault(sender, {})
            keys[epoch] = AESGCM(raw)
            for e in [e for e in keys if (epoch - e) & 255 > 3]:
                del keys[e]
        return None

    def forget(self, slot: int) -> None:
        for d in (self._pairs, self._pubs, self._keys):
            d.pop(slot, None)  # type: ignore[attr-defined]

    def left(self, slot: int) -> list[dict[str, Any]]:
        """Someone left: they must not be able to read what comes next."""
        self.forget(slot)
        self._renew()
        return [self._share(s) for s in self._pairs]

    def seal(self, header: bytes, data: bytes) -> bytes:
        """[header, clear] becomes [header, epoch, counter, encrypted]."""
        n = self._counter.to_bytes(8, "big")
        self._counter += 1
        return header + bytes([self._epoch]) + n + self._cipher.encrypt(b"\0\0\0\0" + n, data, header)

    def open(self, frame: bytes, hl: int) -> bytes | None:
        """`frame` starts with the slot of its sender, then the same layout as `seal`. `hl` is the size of the header, without the slot."""
        if len(frame) < 1 + hl + 9 + 17:
            return None
        key = self._keys.get(frame[0], {}).get(frame[1 + hl])
        if not key:
            return None
        try:
            return key.decrypt(b"\0\0\0\0" + frame[2 + hl:10 + hl], frame[10 + hl:], frame[1:1 + hl])
        except InvalidTag:
            return None
