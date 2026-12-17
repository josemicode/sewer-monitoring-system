import sys
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api


class FakeRecord:
    def __init__(self, sensor_id, time, value):
        self.values = {"sensor_id": sensor_id} if sensor_id is not None else {}
        self._time = time
        self._value = value

    def get_time(self):
        return self._time

    def get_value(self):
        return self._value


class FakeTable:
    def __init__(self, records):
        self.records = records


class FakeQueryApi:
    def __init__(self, records=None, error=None):
        self.records = records or []
        self.error = error

    def query(self, query, org):
        if self.error:
            raise self.error
        return [FakeTable(self.records)]


def ts(hour, minute=0):
    return datetime(2026, 12, 17, hour, minute, tzinfo=timezone.utc)


def test_history_raw_merges_primary_and_secondary_and_deduplicates():
    primary = FakeQueryApi([
        FakeRecord("sensor_0", ts(10, 0), 20.0),
        FakeRecord("sensor_0", ts(10, 1), 21.0),
    ])
    secondary = FakeQueryApi([
        FakeRecord("sensor_0", ts(10, 1), 21.0),
        FakeRecord("sensor_0", ts(10, 2), 22.0),
    ])

    output = api.get_history_raw(
        sensor_id="sensor_0",
        start_date="-1d",
        query_apis=[("primary", primary), ("secondary", secondary)],
    )

    assert output == [
        {"time": ts(10, 0), "value": 20.0},
        {"time": ts(10, 1), "value": 21.0},
        {"time": ts(10, 2), "value": 22.0},
    ]


def test_history_raw_filters_requested_sensor_after_merge():
    primary = FakeQueryApi([FakeRecord("sensor_0", ts(10, 0), 20.0)])
    secondary = FakeQueryApi([FakeRecord("sensor_1", ts(10, 0), 30.0)])

    output = api.get_history_raw(
        sensor_id="sensor_1",
        start_date="-1d",
        query_apis=[("primary", primary), ("secondary", secondary)],
    )

    assert output == [{"time": ts(10, 0), "value": 30.0}]


def test_history_raw_raises_404_when_no_data():
    primary = FakeQueryApi([])
    secondary = FakeQueryApi([])

    try:
        api.get_history_raw(
            sensor_id="sensor_0",
            start_date="-1d",
            query_apis=[("primary", primary), ("secondary", secondary)],
        )
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("Expected 404")


def test_history_aggregated_recomputes_from_merged_readings():
    primary = FakeQueryApi([
        FakeRecord("sensor_0", ts(10, 5), 20.0),
        FakeRecord("sensor_0", ts(10, 40), 22.0),
    ])
    secondary = FakeQueryApi([
        FakeRecord("sensor_0", ts(10, 20), 24.0),
        FakeRecord("sensor_0", ts(11, 10), 30.0),
    ])

    output = api.get_history_aggregated(
        start_date="-1d",
        aggregation="hour",
        query_apis=[("primary", primary), ("secondary", secondary)],
    )

    assert len(output) == 2
    assert output[0] == {
        "time": ts(10, 0),
        "sensor_id": "sensor_0",
        "min": 20.0,
        "max": 24.0,
        "avg": 22.0,
        "std": (8 / 3) ** 0.5,
    }
    assert output[1]["time"] == ts(11, 0)
    assert output[1]["avg"] == 30.0


def test_history_query_falls_back_to_available_instance():
    primary = FakeQueryApi(error=ConnectionError("down"))
    secondary = FakeQueryApi([FakeRecord("sensor_0", ts(10, 0), 21.0)])

    output = api.get_history_raw(
        sensor_id="sensor_0",
        start_date="-1d",
        query_apis=[("primary", primary), ("secondary", secondary)],
    )

    assert output == [{"time": ts(10, 0), "value": 21.0}]


def test_history_query_raises_503_when_all_instances_error():
    primary = FakeQueryApi(error=ConnectionError("down"))
    secondary = FakeQueryApi(error=ConnectionError("down"))

    try:
        api.get_history_raw(
            sensor_id="sensor_0",
            start_date="-1d",
            query_apis=[("primary", primary), ("secondary", secondary)],
        )
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Expected 503")


def test_history_records_skip_incomplete_values():
    primary = FakeQueryApi([
        FakeRecord("sensor_0", ts(10, 0), None),
        FakeRecord(None, ts(10, 1), 21.0),
        FakeRecord("sensor_0", ts(10, 2), 22.0),
    ])

    output = api.get_history_raw(
        sensor_id="sensor_0",
        start_date="-1d",
        query_apis=[("primary", primary)],
    )

    assert output == [{"time": ts(10, 2), "value": 22.0}]
