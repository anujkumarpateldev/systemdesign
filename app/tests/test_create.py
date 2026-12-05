"""Stage 11: idempotent creates and custom aliases, against a throwaway SQLite file.

The concurrent case (many copies of one request at the same instant) needs Postgres
row locks to be meaningful; run `python3 race.py idempotency` for that.
"""
import os
import tempfile

import pytest

os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "snip-test.db")

from fastapi.testclient import TestClient  # noqa: E402

from snip.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:  # runs the startup hook, which creates the schema
        yield c


def post(client, body, key=None):
    headers = {"Idempotency-Key": key} if key else {}
    return client.post("/links", json=body, headers=headers)


def test_without_key_every_post_creates_a_new_link(client):
    a = post(client, {"url": "https://example.com/a"})
    b = post(client, {"url": "https://example.com/a"})
    assert a.status_code == b.status_code == 201
    assert a.json()["code"] != b.json()["code"]


def test_retry_with_same_key_replays_the_first_result(client):
    first = post(client, {"url": "https://example.com/b"}, key="k-retry")
    again = post(client, {"url": "https://example.com/b"}, key="k-retry")
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json()
    assert again.headers.get("Idempotent-Replayed") == "true"
    assert "Idempotent-Replayed" not in first.headers


def test_same_key_with_different_body_is_rejected(client):
    post(client, {"url": "https://example.com/c"}, key="k-mismatch")
    r = post(client, {"url": "https://example.com/OTHER"}, key="k-mismatch")
    assert r.status_code == 422


def test_invalid_key_is_rejected(client):
    assert post(client, {"url": "https://example.com/d"}, key="has spaces").status_code == 400


def test_alias_is_first_come_first_served(client):
    first = post(client, {"url": "https://example.com/e", "alias": "launch"})
    second = post(client, {"url": "https://example.com/f", "alias": "launch"})
    assert first.status_code == 201 and first.json()["code"] == "launch"
    assert second.status_code == 409
    redirect = client.get("/launch", follow_redirects=False)
    assert redirect.status_code == 302 and redirect.headers["location"] == "https://example.com/e"


def test_alias_retry_with_key_is_not_a_conflict(client):
    # The client's first attempt succeeded but the reply was lost. Its retry must get the
    # link back, not "409 alias taken" by itself.
    first = post(client, {"url": "https://example.com/g", "alias": "mine"}, key="k-alias")
    retry = post(client, {"url": "https://example.com/g", "alias": "mine"}, key="k-alias")
    assert first.status_code == retry.status_code == 201
    assert retry.json()["code"] == "mine"


def test_reserved_alias(client):
    assert post(client, {"url": "https://example.com/h", "alias": "readyz"}).status_code == 409
