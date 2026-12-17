import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api


class FakeClient:
    instances = []
    ping_results = []

    def __init__(self, url, token, org):
        self.url = url
        self.closed = False
        self.ping_result = self.ping_results.pop(0)
        FakeClient.instances.append(self)

    def ping(self):
        return self.ping_result

    def close(self):
        self.closed = True

    def query_api(self):
        return ("query", self.url)


@pytest.fixture
def fake_client(monkeypatch):
    FakeClient.instances = []
    monkeypatch.setattr(api, "InfluxDBClient", FakeClient)
    return FakeClient


def test_query_apis_dependency_closes_all_clients(fake_client):
    fake_client.ping_results = [True, True]

    dep = api.get_influx_query_apis()
    query_apis = next(dep)
    assert query_apis == [
        (api.INFLUXDB_URL_PRIMARY, ("query", api.INFLUXDB_URL_PRIMARY)),
        (api.INFLUXDB_URL_SECONDARY, ("query", api.INFLUXDB_URL_SECONDARY)),
    ]

    with pytest.raises(StopIteration):
        next(dep)

    assert all(client.closed for client in fake_client.instances)


def test_query_apis_dependency_closes_clients_when_endpoint_raises(fake_client):
    fake_client.ping_results = [True, False]

    dep = api.get_influx_query_apis()
    next(dep)
    with pytest.raises(RuntimeError):
        dep.throw(RuntimeError("boom"))

    assert fake_client.instances[0].closed


def test_get_influx_client_returns_primary_and_closes_unused_secondary(fake_client):
    fake_client.ping_results = [True, True]

    client = api.get_influx_client()

    assert client.url == api.INFLUXDB_URL_PRIMARY
    assert not fake_client.instances[0].closed
    assert fake_client.instances[1].closed


def test_get_influx_client_closes_failed_ping_and_uses_secondary(fake_client):
    fake_client.ping_results = [False, True]

    client = api.get_influx_client()

    assert client.url == api.INFLUXDB_URL_SECONDARY
    assert len(fake_client.instances) == 2
    assert fake_client.instances[0].closed
    assert not fake_client.instances[1].closed


def test_get_influx_client_closes_client_on_ping_exception(fake_client, monkeypatch):
    original_init = FakeClient.__init__

    def init_with_error(self, url, token, org):
        original_init(self, url, token, org)
        if url == api.INFLUXDB_URL_PRIMARY:
            self.ping = MagicMock(side_effect=ConnectionError("down"))

    monkeypatch.setattr(fake_client, "__init__", init_with_error)
    fake_client.ping_results = [True, True]

    client = api.get_influx_client()

    assert client.url == api.INFLUXDB_URL_SECONDARY
    assert fake_client.instances[0].closed
    assert not fake_client.instances[1].closed


def test_get_influx_client_raises_503_when_all_down(fake_client):
    fake_client.ping_results = [False, False]

    with pytest.raises(HTTPException) as exc_info:
        api.get_influx_client()

    assert exc_info.value.status_code == 503
    assert all(client.closed for client in fake_client.instances)


def test_get_influx_client_raises_503_when_all_raise(fake_client, monkeypatch):
    def init_failing(self, url, token, org):
        FakeClient.__init__(self, url, token, org)

    monkeypatch.setattr(fake_client, "__init__", init_failing)
    monkeypatch.setattr(
        fake_client,
        "ping",
        MagicMock(side_effect=ConnectionError("down")),
    )

    with pytest.raises(HTTPException) as exc_info:
        api.get_influx_client()

    assert exc_info.value.status_code == 503
    assert all(client.closed for client in fake_client.instances)
