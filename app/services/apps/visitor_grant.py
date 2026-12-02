"""The grant that says a member is using an app (docs/CONTRACTS.md, section 9.5).

An app that uses each visitor's own model provider and connectors
(``apps.connectors_from = "visitor"``) has to show the Portal, with every
call, whom the call is for. The visitor header cannot do that: the app holds
the key it is signed with (app/services/apps/visitor.py), so the app could
name any member. A grant is signed with a key only the Portal has::

    g1.<payload>.<signature>
    payload   = base64url(no padding) of {"app": "<app id>", "exp": <unix seconds>, "sub": <user id>}
    signature = base64url(no padding) of HMAC-SHA256(key, "g1." + payload)

The Portal gives one to the app host when it lets a member into such an app
(the hand-off and every access check), the gateway passes it to the app
inside the visitor header, and the app's SDK sends that header back with its
calls. Host and app only ever pass it on.

A grant is valid for twelve hours, long enough for a page that keeps one
connection open all day (Streamlit), and it is only half of the answer: on
every call the Portal also asks whether the member may still open the app and
still allows it to use their settings (app/api/app_sdk.py).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import time
from typing import Any, Optional

from app.config import get_settings

VERSION = "g1"
LIFETIME_SECONDS = 12 * 3600
MAX_LENGTH = 512

_KEY_CONTEXT = b"app-visitor-grant:v1"
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")


def _key() -> bytes:
    """A key of its own, made from the Portal's secret: a grant is no other token of the Portal's, and none is a grant."""
    secret = str(get_settings().secret_key or "").encode("utf-8")
    return hmac.new(secret, _KEY_CONTEXT, hashlib.sha256).digest()


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue(app_id: Any, user_id: Any, *, now: Optional[float] = None) -> str:
    """A grant for the member ``user_id`` on the app ``app_id``, valid from now for ``LIFETIME_SECONDS``."""
    current = time.time() if now is None else now
    body = {"app": str(app_id), "exp": int(current) + LIFETIME_SECONDS, "sub": int(user_id)}
    payload = _b64encode(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    signature = _b64encode(hmac.new(_key(), f"{VERSION}.{payload}".encode("ascii"), hashlib.sha256).digest())
    return f"{VERSION}.{payload}.{signature}"


def verify(token: Any, app_id: Any, *, now: Optional[float] = None) -> Optional[int]:
    """The member a grant names, when the Portal signed it for ``app_id`` and it has not run out; None for anything else."""
    if not isinstance(token, str):
        return None
    value = token.strip()
    if not value or len(value) > MAX_LENGTH:
        return None
    parts = value.split(".")
    if len(parts) != 3 or parts[0] != VERSION or not _B64URL.match(parts[1]) or not _B64URL.match(parts[2]):
        return None
    try:
        presented = _b64decode(parts[2])
        expected = hmac.new(_key(), f"{VERSION}.{parts[1]}".encode("ascii"), hashlib.sha256).digest()
    except (binascii.Error, ValueError):
        return None
    if not hmac.compare_digest(presented, expected):
        return None
    try:
        body = json.loads(_b64decode(parts[1]).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(body, dict) or body.get("app") != str(app_id):
        return None
    expires = body.get("exp")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        return None
    if (time.time() if now is None else now) > expires:
        return None
    subject = body.get("sub")
    if isinstance(subject, bool) or not isinstance(subject, int) or subject < 1:
        return None
    return subject
