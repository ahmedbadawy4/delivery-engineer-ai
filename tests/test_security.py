from delivery_engineer_ai.security import (
    SLACK_TOLERANCE_SECONDS,
    slack_signature,
    verify_gitlab_token,
    verify_slack,
)

SECRET = "signing-secret-for-tests"
BODY = b'{"type":"event_callback"}'
NOW = 1_800_000_000


def signed(ts=NOW, body=BODY, secret=SECRET):
    return str(ts), slack_signature(secret, str(ts), body)


def test_a_correct_signature_is_accepted():
    ts, sig = signed()
    assert verify_slack(SECRET, ts, sig, BODY, now=NOW)


def test_signature_matches_the_documented_construction():
    # v0=HMAC_SHA256(secret, "v0:<timestamp>:<body>") in hex.
    import hashlib
    import hmac

    expected = hmac.new(
        SECRET.encode(), b"v0:" + str(NOW).encode() + b":" + BODY, hashlib.sha256
    ).hexdigest()
    assert slack_signature(SECRET, str(NOW), BODY) == f"v0={expected}"


def test_wrong_secret_body_or_signature_is_refused():
    ts, sig = signed()
    assert not verify_slack("other-secret", ts, sig, BODY, now=NOW)
    assert not verify_slack(SECRET, ts, sig, BODY + b" ", now=NOW)
    assert not verify_slack(SECRET, ts, sig[:-1] + "0", BODY, now=NOW)


def test_missing_parts_are_refused():
    ts, sig = signed()
    assert not verify_slack("", ts, sig, BODY, now=NOW)
    assert not verify_slack(SECRET, None, sig, BODY, now=NOW)
    assert not verify_slack(SECRET, ts, None, BODY, now=NOW)
    assert not verify_slack(SECRET, "not-a-number", sig, BODY, now=NOW)


def test_old_and_future_timestamps_are_refused():
    old = NOW - SLACK_TOLERANCE_SECONDS - 1
    ts, sig = signed(ts=old)
    assert not verify_slack(SECRET, ts, sig, BODY, now=NOW)
    ts, sig = signed(ts=NOW + SLACK_TOLERANCE_SECONDS + 1)
    assert not verify_slack(SECRET, ts, sig, BODY, now=NOW)
    ts, sig = signed(ts=NOW - SLACK_TOLERANCE_SECONDS)
    assert verify_slack(SECRET, ts, sig, BODY, now=NOW)


def test_gitlab_token():
    assert verify_gitlab_token("s3cret", "s3cret")
    assert not verify_gitlab_token("s3cret", "other")
    assert not verify_gitlab_token("s3cret", None)
    assert not verify_gitlab_token("", "")
    assert not verify_gitlab_token("", "anything")
