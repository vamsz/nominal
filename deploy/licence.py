"""Issue REDline customer licences (vendor side only; never ship this or the key).

    python deploy/licence.py keygen                       # once: writes ~/.redline/licence_signing_key.pem
    python deploy/licence.py issue "DRDO ADE" 365 50      # customer, days, max users -> redline.lic on stdout

Back up the signing key offline: lose it and you cannot issue licences for builds that embed its public key."""

import pathlib
import sys
import time
import uuid

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

KEY = pathlib.Path.home() / ".redline" / "licence_signing_key.pem"


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "keygen":
        if KEY.exists():
            sys.exit(f"{KEY} already exists; refusing to overwrite a signing key")
        KEY.parent.mkdir(parents=True, exist_ok=True)
        k = Ed25519PrivateKey.generate()
        KEY.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        print(k.public_key().public_bytes(serialization.Encoding.PEM,
                                          serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    elif cmd == "issue" and len(sys.argv) == 5:
        customer, days, users = sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
        now = int(time.time())
        print(jwt.encode({"sub": customer, "iat": now, "exp": now + days * 86400, "max_users": users,
                          "jti": str(uuid.uuid4())}, KEY.read_text(), algorithm="EdDSA"))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
