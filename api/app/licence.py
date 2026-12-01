"""Offline licence: an EdDSA-signed JWT (sub = customer, exp, max_users) passed in REDLINE_LICENSE.

Only the compiled release build enforces it (Nuitka sets `__compiled__`); running from source (dev, tests) does not.
Issue licences with deploy/licence.py; the private key never leaves the vendor's machine."""

import os
import time

import jwt

PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAyCg5HufLvmtBq4/AmUB8G+5HZTVNxUoX9pjBZgCGPP0=
-----END PUBLIC KEY-----
"""
ENFORCED = "__compiled__" in globals()


class LicenceError(Exception):
    pass


def verify(token: str, key: str = PUBLIC_KEY) -> dict:
    try:
        return jwt.decode(token.strip(), key, algorithms=["EdDSA"], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError as e:
        raise LicenceError(f"REDline licence invalid: {e}. Install the redline.lic from your vendor.") from e


def expired(claims: dict | None) -> bool:
    return claims is not None and claims["exp"] < time.time()


CLAIMS = verify(os.environ.get("REDLINE_LICENSE", "")) if ENFORCED else None  # no valid licence: refuses to start
