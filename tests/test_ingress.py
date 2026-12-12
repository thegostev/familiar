import hashlib
import hmac


def test_valid_signature_accepts_correct_hmac(srv):
    raw = b'{"a":1}'
    sig = hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()
    assert srv.valid_signature(raw, sig)


def test_valid_signature_rejects_wrong_or_missing(srv):
    assert not srv.valid_signature(b"x", "deadbeef")
    assert not srv.valid_signature(b"x", None)
