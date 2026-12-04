"""Signing the desktop app in: the member approves it in their browser.

The app cannot ask for a password: members sign in to the Portal through the
company's identity provider, in a browser. So the app opens the Portal's
approval page in the member's browser, where they are signed in already,
and waits on a port of the same computer (docs/DESKTOP_CONTRACT.md):

1. The app makes a secret (the verifier) and sends the browser to the
   approval page with its SHA-256 (the challenge), a ``state`` of its own,
   the port it listens on and the computer's name.
2. The member reads which computer asks and presses Allow. The Portal sends
   the browser to ``http://127.0.0.1:<port>/callback`` with a code. Nothing
   but that address on the member's own computer is ever redirected to.
3. The app trades the code and the verifier for a token (``tokens``).

The code is worth nothing without the verifier, which never left the app,
so another program on the computer that catches the redirect gains nothing.
It is good for ``CODE_MAX_AGE`` seconds and for one token.

Nothing here is stored: the form's value, the parked request and the code
are signed with the Portal's secret key and carry their own age.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import re
import secrets
from typing import Any, Mapping, Optional
from urllib.parse import urlencode

from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.config import get_settings
from app.services.desktop.tokens import clean_device_name

# How long the approval page may stay open before its button stops working.
FORM_MAX_AGE = 60 * 60
# How long the app has to trade the code. It does so at once.
CODE_MAX_AGE = 120
# How long a request waits while the member signs in to the Portal first.
REQUEST_MAX_AGE = 10 * 60
REQUEST_COOKIE = "portal_desktop_request"

_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
_STATE = re.compile(r"[A-Za-z0-9_-]{8,128}")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
PORT_MIN, PORT_MAX = 1024, 65535


@dataclass(frozen=True)
class SignInRequest:
    """What the app asks for: its challenge and state, where it listens, and the computer's name."""

    challenge: str
    state: str
    port: int
    name: str

    def callback(self, **params: str) -> str:
        """The app's own address on the member's computer, with ``state`` and ``params``."""
        return f"http://127.0.0.1:{self.port}/callback?{urlencode({**params, 'state': self.state})}"

    def fields(self) -> dict[str, str]:
        return {"challenge": self.challenge, "state": self.state, "port": str(self.port), "name": self.name}


def parse_request(values: Mapping[str, Any]) -> Optional[SignInRequest]:
    """The request in ``values`` (a query string, a form, a parked cookie), or None when any part is off."""
    challenge = values.get("challenge")
    state = values.get("state")
    if not isinstance(challenge, str) or not _CHALLENGE.fullmatch(challenge):
        return None
    if not isinstance(state, str) or not _STATE.fullmatch(state):
        return None
    try:
        port = int(str(values.get("port") or ""), 10)
    except ValueError:
        return None
    if not PORT_MIN <= port <= PORT_MAX:
        return None
    return SignInRequest(challenge=challenge, state=state, port=port, name=clean_device_name(values.get("name")))


def _serializer(purpose: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(str(get_settings().secret_key or ""), salt=f"desktop-sign-in-{purpose}")


def _loads(purpose: str, value: Any, max_age: int) -> Any:
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    try:
        return _serializer(purpose).loads(value, max_age=max_age)
    except BadSignature:  # SignatureExpired is one too
        return None


def park(request: SignInRequest) -> str:
    """The request as a cookie value, kept while the member signs in to the Portal."""
    return _serializer("request").dumps(request.fields())


def parked(value: Any) -> Optional[SignInRequest]:
    data = _loads("request", value, REQUEST_MAX_AGE)
    return parse_request(data) if isinstance(data, dict) else None


def _form_subject(user_id: int, request: SignInRequest) -> list:
    return [int(user_id), request.challenge, request.state, request.port, request.name]


def form_token(user_id: int, request: SignInRequest) -> str:
    """What the approval page's form carries: made for this member and this request."""
    return _serializer("form").dumps(_form_subject(user_id, request))


def form_token_matches(token: Any, user_id: int, request: SignInRequest) -> bool:
    return _loads("form", token, FORM_MAX_AGE) == _form_subject(user_id, request)


def devices_token(user_id: int) -> str:
    """What the forms of the member's list of computers carry."""
    return _serializer("devices").dumps([int(user_id)])


def devices_token_matches(token: Any, user_id: int) -> bool:
    return _loads("devices", token, FORM_MAX_AGE) == [int(user_id)]


def releases_token(user_id: int) -> str:
    """What the forms of the administrator's releases page carry."""
    return _serializer("releases").dumps([int(user_id)])


def releases_token_matches(token: Any, user_id: int) -> bool:
    return _loads("releases", token, FORM_MAX_AGE) == [int(user_id)]


@dataclass(frozen=True)
class Approval:
    user_id: int
    challenge: str
    grant_id: str


def new_code(user_id: int, request: SignInRequest) -> str:
    """The code an approval ends in: who approved, for which challenge, under a fresh grant id."""
    return _serializer("code").dumps({"u": int(user_id), "c": request.challenge, "g": secrets.token_urlsafe(24)})


def read_code(code: Any) -> Optional[Approval]:
    data = _loads("code", code, CODE_MAX_AGE)
    if not isinstance(data, dict):
        return None
    user_id, challenge, grant_id = data.get("u"), data.get("c"), data.get("g")
    if not isinstance(user_id, int) or not isinstance(challenge, str) or not isinstance(grant_id, str) or not grant_id:
        return None
    return Approval(user_id=user_id, challenge=challenge, grant_id=grant_id)


def verifier_matches(verifier: Any, challenge: str) -> bool:
    """Whether ``verifier`` is the secret ``challenge`` was made from (base64url of its SHA-256, no padding)."""
    if not isinstance(verifier, str) or not _VERIFIER.fullmatch(verifier):
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    made = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return hmac.compare_digest(made, challenge)
