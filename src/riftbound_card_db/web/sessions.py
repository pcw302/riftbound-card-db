"""The session cookie, made tolerant of a computer clock that jumps back a little.

Starlette signs the session cookie with a timestamp (itsdangerous.TimestampSigner) and
refuses a cookie whose timestamp is in the future. WSL (and some laptops after sleep)
correct their clock by stepping it back a few seconds: a cookie signed just before such a
step then looks "signed in the future", is thrown away, and the person is suddenly signed
out (or a Google sign-in fails, because its `state` is kept in the same cookie). Measured
on this project's WSL machine: a 2.5 s step back within 30 s.

So the signature is still checked exactly as before (nobody can forge or edit a cookie),
but a timestamp up to CLOCK_SLACK_SECONDS in the future is accepted.
"""

import time
from datetime import datetime
from typing import Literal

import itsdangerous
from itsdangerous import SignatureExpired
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp

CLOCK_SLACK_SECONDS = 60


class ClockSlackSigner(itsdangerous.TimestampSigner):
    def unsign(  # type: ignore[override]  # Starlette only calls unsign(data, max_age=...)
        self, signed_value: str | bytes, max_age: int | None = None, return_timestamp: bool = False
    ) -> bytes | tuple[bytes, datetime]:
        # max_age=None: itsdangerous checks only the signature (BadSignature if forged);
        # the age is checked here instead, allowing for a clock that stepped back.
        value, signed_at = super().unsign(signed_value, max_age=None, return_timestamp=True)
        if max_age is not None:
            age = time.time() - signed_at.timestamp()
            if not -CLOCK_SLACK_SECONDS <= age <= max_age:
                raise SignatureExpired(f"Signature age {age:.0f} s is outside -{CLOCK_SLACK_SECONDS}..{max_age} s",
                                       payload=value, date_signed=signed_at)
        return (value, signed_at) if return_timestamp else value


class ClockSafeSessionMiddleware(SessionMiddleware):
    """Starlette's SessionMiddleware (same cookie, same settings) with ClockSlackSigner."""

    def __init__(self, app: ASGIApp, secret_key: str, max_age: int, same_site: Literal["lax", "strict", "none"],
                 https_only: bool) -> None:
        super().__init__(app, secret_key, max_age=max_age, same_site=same_site, https_only=https_only)
        self.signer = ClockSlackSigner(secret_key)
