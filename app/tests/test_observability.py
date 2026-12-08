"""Stage 09: metrics, request ids and the wide log line, against a throwaway SQLite file."""
import json
import logging
import os
import tempfile

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "snip-obs.db"))

from fastapi.testclient import TestClient  # noqa: E402

from snip import observability as obs  # noqa: E402
from snip.main import app, db_breaker  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app, follow_redirects=False) as c:
        yield c


def sample(name, **labels):
    """Current value of one metric series in the default registry (0 if absent)."""
    from prometheus_client import REGISTRY

    value = REGISTRY.get_sample_value(name, labels)
    return value or 0.0


def test_metrics_use_the_route_template_not_the_code(client):
    code = client.post("/links", json={"url": "https://example.com/m"}).json()["code"]
    before = sample("snip_http_requests_total", method="GET", route="/{code}", status="302")
    client.get(f"/{code}")
    client.get(f"/{code}")
    after = sample("snip_http_requests_total", method="GET", route="/{code}", status="302")
    assert after - before == 2

    text = client.get("/metrics").text
    assert 'route="/{code}"' in text
    assert code not in text  # a short code as a label would be one time series per link


def test_404s_and_latency_are_recorded(client):
    before = sample("snip_http_requests_total", method="GET", route="/{code}", status="404")
    count_before = sample("snip_http_request_duration_seconds_count", method="GET", route="/{code}")
    client.get("/doesnotexist")
    assert sample("snip_http_requests_total", method="GET", route="/{code}", status="404") - before == 1
    assert sample("snip_http_request_duration_seconds_count", method="GET", route="/{code}") - count_before == 1


def test_db_calls_are_timed_by_operation_and_outcome(client):
    before = sample("snip_db_call_duration_seconds_count", op="insert_link", outcome="ok")
    client.post("/links", json={"url": "https://example.com/db"})
    assert sample("snip_db_call_duration_seconds_count", op="insert_link", outcome="ok") - before == 1


def test_request_id_is_echoed_or_generated(client):
    r = client.get("/livez")
    assert "x-request-id" not in r.headers  # health checks skip the middleware
    r = client.get("/nope", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"
    r = client.get("/nope")
    assert len(r.headers["x-request-id"]) == 32


def test_one_wide_json_log_line_per_request(client, caplog):
    caplog.set_level(logging.INFO, logger="snip.access")
    client.get("/nope", headers={"X-Request-ID": "wide-1"})
    records = [r for r in caplog.records if r.name == "snip.access"]
    assert len(records) == 1
    line = json.loads(obs.JsonFormatter().format(records[0]))
    assert line["status"] == 404
    assert line["route"] == "/{code}"
    assert line["path"] == "/nope"  # the high-cardinality detail lives in the log, not the metric
    assert "duration_ms" in line


def test_taken_aliases_do_not_open_the_circuit_breaker(client):
    """Regression: IntegrityError used to count as 'database unavailable'."""
    client.post("/links", json={"url": "https://example.com/a", "alias": "busy"})
    for _ in range(5):
        assert client.post("/links", json={"url": "https://example.com/a", "alias": "busy"}).status_code == 409
    assert db_breaker.state == "closed"
    assert client.post("/links", json={"url": "https://example.com/after"}).status_code == 201
