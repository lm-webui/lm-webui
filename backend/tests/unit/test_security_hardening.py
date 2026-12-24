"""Hermetic tests: token type claims, password policy, rate limiter, atomic upload naming.

Run directly: python3 tests/unit/test_security_hardening.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def test_token_types():
    from app.security.auth.core import create_access_token, create_refresh_token, verify_token

    access = create_access_token(7, role="user", permissions=["chat.use"])
    refresh = create_refresh_token(7, role="user", permissions=["chat.use"], remember=False)

    assert verify_token(access, expected_type="access")["id"] == 7
    r = verify_token(refresh, expected_type="refresh")
    assert r["id"] == 7 and r["remember"] is False

    for bad_call in (
        lambda: verify_token(refresh, expected_type="access"),
        lambda: verify_token(access, expected_type="refresh"),
    ):
        try:
            bad_call()
            assert False, "type confusion accepted"
        except ValueError:
            pass


def test_password_policy():
    from app.security.auth.core import validate_password

    validate_password("abcd1234")
    for weak in ("", "short1", "abcdefgh", None):
        try:
            validate_password(weak)
            assert False, f"weak password accepted: {weak!r}"
        except ValueError:
            pass


def test_rate_limiter():
    from app.security.rate_limit import SlidingWindowLimiter

    lim = SlidingWindowLimiter(max_events=3, window_seconds=60)
    assert lim.retry_after("k") == 0
    for _ in range(3):
        lim.record_failure("k")
    assert lim.retry_after("k") > 0
    assert lim.retry_after("other") == 0
    lim.clear("k")
    assert lim.retry_after("k") == 0


def test_reserve_dest_no_overwrite():
    from app.routes.upload import _reserve_dest
    from app.core.error_handlers import ValidationException

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        p1, fd1 = _reserve_dest(base, "doc.txt")
        os.close(fd1)
        p2, fd2 = _reserve_dest(base, "doc.txt")
        os.close(fd2)
        assert p1.name == "doc.txt" and p2.name == "doc-1.txt"

        try:
            _reserve_dest(base, "doc.txt", unique=False)
            assert False, "non-unique reservation allowed a duplicate"
        except FileExistsError:
            pass

        try:
            _reserve_dest(base, "../escape.txt")
            assert False, "traversal allowed"
        except ValidationException:
            pass


if __name__ == "__main__":
    test_token_types()
    test_password_policy()
    test_rate_limiter()
    test_reserve_dest_no_overwrite()
    print("security-hardening-tests-ok")
