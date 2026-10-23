"""The session cookie survives a clock that steps back a little (web/sessions.py)."""

import time

import pytest
from itsdangerous import BadSignature, SignatureExpired, TimestampSigner

from riftbound_card_db.web.sessions import CLOCK_SLACK_SECONDS, ClockSlackSigner

MAX_AGE = 3600


class SignedAt(TimestampSigner):
    """Signs as if the clock said `now + offset`."""

    def __init__(self, offset: float) -> None:
        super().__init__("secret")
        self.offset = offset

    def get_timestamp(self) -> int:
        return int(time.time() + self.offset)


def test_a_cookie_from_a_few_seconds_in_the_future_is_kept() -> None:
    # Starlette's own signer refuses this one: that is what signed people out.
    with pytest.raises(SignatureExpired):
        TimestampSigner("secret").unsign(SignedAt(5).sign(b"data"), max_age=MAX_AGE)
    assert ClockSlackSigner("secret").unsign(SignedAt(5).sign(b"data"), max_age=MAX_AGE) == b"data"


def test_too_far_in_the_future_or_too_old_is_refused() -> None:
    with pytest.raises(SignatureExpired):
        ClockSlackSigner("secret").unsign(SignedAt(CLOCK_SLACK_SECONDS + 10).sign(b"data"), max_age=MAX_AGE)
    with pytest.raises(SignatureExpired):
        ClockSlackSigner("secret").unsign(SignedAt(-MAX_AGE - 10).sign(b"data"), max_age=MAX_AGE)


def test_forged_cookies_are_still_refused() -> None:
    signed = SignedAt(0).sign(b"data")
    with pytest.raises(BadSignature):
        ClockSlackSigner("secret").unsign(signed.replace(b"data", b"evil"), max_age=MAX_AGE)
    with pytest.raises(BadSignature):
        ClockSlackSigner("another secret").unsign(signed, max_age=MAX_AGE)
