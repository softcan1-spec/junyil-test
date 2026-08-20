import json

import pytest

from investment_agents.agents import (
    CollectionItemStatus,
    CollectionRunStatus,
    CollectionTask,
    DataCollectorAgent,
    fred_collection_tasks,
)
from investment_agents.connectors import FredApiError
from investment_agents.domain import DataSource
from investment_agents.storage import SqliteStore


def test_collector_saves_payload_and_audit_run(tmp_path) -> None:
    with SqliteStore(tmp_path / "collector.db") as store:
        report = DataCollectorAgent(store).collect(
            [
                CollectionTask(
                    source=DataSource.DART,
                    dataset="company",
                    entity_key="00126380",
                    source_url="https://opendart.fss.or.kr/api/company.json",
                    fetch=lambda: {"corp_name": "삼성전자"},
                )
            ],
            request={"kind": "test", "corp_code": "00126380"},
        )
        run = store.connection.execute(
            "SELECT status, request_json FROM collection_runs WHERE id = ?",
            (report.run_id,),
        ).fetchone()
        item = store.connection.execute(
            "SELECT status, raw_payload_id, error_type FROM collection_items WHERE run_id = ?",
            (report.run_id,),
        ).fetchone()

    assert report.status == CollectionRunStatus.SUCCEEDED
    assert report.succeeded == 1
    assert run is not None
    assert run["status"] == "succeeded"
    assert json.loads(run["request_json"])["corp_code"] == "00126380"
    assert item is not None
    assert item["status"] == "succeeded"
    assert item["raw_payload_id"] == report.items[0].raw_payload_id
    assert item["error_type"] is None


def test_collector_isolates_failure_without_storing_error_message(tmp_path) -> None:
    def fail() -> dict[str, object]:
        raise FredApiError("do-not-store-this-secret")

    tasks = [
        CollectionTask(
            source=DataSource.FRED,
            dataset="series",
            entity_key="GDP",
            source_url="https://api.stlouisfed.org/fred/series",
            fetch=lambda: {"id": "GDP"},
        ),
        CollectionTask(
            source=DataSource.MARKET,
            dataset="current-price",
            entity_key="KRX:005930",
            source_url="https://api.nhplug.com:8443/krstock/quote/v1/currentPrice",
            fetch=fail,
        ),
    ]

    with SqliteStore(tmp_path / "collector.db") as store:
        report = DataCollectorAgent(store).collect(tasks, request={"kind": "test"})
        database_dump = " ".join(
            str(value)
            for row in store.connection.execute("SELECT * FROM collection_items").fetchall()
            for value in tuple(row)
        )

    assert report.status == CollectionRunStatus.PARTIAL
    assert report.succeeded == 1
    assert report.failed == 1
    assert report.items[1].status == CollectionItemStatus.FAILED
    assert report.items[1].error_type == "FredApiError"
    assert "do-not-store-this-secret" not in database_dump


def test_collector_rejects_duplicate_task_identity(tmp_path) -> None:
    task = CollectionTask(
        source=DataSource.FRED,
        dataset="series",
        entity_key="GDP",
        source_url="https://api.stlouisfed.org/fred/series",
        fetch=lambda: {"id": "GDP"},
    )
    with (
        SqliteStore(tmp_path / "collector.db") as store,
        pytest.raises(ValueError, match="unique"),
    ):
        DataCollectorAgent(store).collect([task, task], request={"kind": "test"})


def test_fred_task_builder_binds_each_series_id() -> None:
    class FakeFredClient:
        def get_series(self, series_id: str) -> dict[str, str]:
            return {"id": series_id}

        def get_observations(self, series_id: str, **_: object) -> list[dict[str, str]]:
            return [{"series_id": series_id}]

    tasks = fred_collection_tasks(FakeFredClient(), series_ids=["GDP", "FEDFUNDS"])

    assert tasks[0].fetch()["id"] == "GDP"
    assert tasks[2].fetch()["id"] == "FEDFUNDS"
