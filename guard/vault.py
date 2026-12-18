"""Keep the scan's saved files private in a public repo.

state.json (alerts already sent), journal.csv (your trade results) and
latest.json (the last scan) are needed between runs, so the scan saves them to
the repo. They are saved locked (AES-256-GCM) as *.enc files. The key comes
from the TELEGRAM_BOT_TOKEN secret that the scan and the chat bot already have,
so no new secret is needed and nobody who reads the repo can open them.

    python -m guard.vault open   # *.enc -> plain files, before a scan
    python -m guard.vault seal   # plain files -> *.enc, before saving
"""
import base64
import hashlib
import os
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FILES = ("state.json", "journal.csv", "latest.json")
PREFIX = b"SGV1:"


def _key():
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        return None
    return hashlib.sha256(b"setup-guard-vault:" + token.encode()).digest()


def seal_bytes(data: bytes, key: bytes) -> bytes:
    nonce = os.urandom(12)
    return PREFIX + base64.b64encode(nonce + AESGCM(key).encrypt(nonce, data, None))


def open_bytes(blob: bytes, key: bytes) -> bytes:
    raw = base64.b64decode(blob.strip()[len(PREFIX):])
    return AESGCM(key).decrypt(raw[:12], raw[12:], None)


def main(cmd: str) -> int:
    key = _key()
    if key is None:
        print("vault: no TELEGRAM_BOT_TOKEN, so nothing is opened or saved")
        return 1
    for name in FILES:
        enc = name + ".enc"
        if cmd == "open" and os.path.exists(enc):
            try:
                with open(enc, "rb") as f:
                    data = open_bytes(f.read(), key)
            except Exception as e:  # wrong key or damaged file: start that file fresh
                print(f"vault: could not open {enc} ({type(e).__name__}); keeping {name} as is")
                continue
            with open(name, "wb") as f:
                f.write(data)
        elif cmd == "seal" and os.path.exists(name):
            with open(name, "rb") as f:
                blob = seal_bytes(f.read(), key)
            with open(enc, "wb") as f:
                f.write(blob)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
