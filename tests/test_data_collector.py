import json

import pytest

from investment_agents.agents import (
    CollectionItemStatus,
    CollectionRunStatus,
    CollectionTask,
    DataCollectorAgent,
    dart_historical_collection_tasks,
    fred_collection_tasks,
    nhplug_history_collection_tasks,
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


def test_collector_finalizes_run_when_unexpected_error_escapes(tmp_path) -> None:
    def crash() -> dict[str, object]:
        raise RuntimeError("unexpected storage or programming error")

    task = CollectionTask(
        source=DataSource.SEC,
        dataset="unexpected",
        entity_key="0000320193",
        source_url="https://data.sec.gov/test",
        fetch=crash,
    )
    with SqliteStore(tmp_path / "collector.db") as store:
        with pytest.raises(RuntimeError, match="unexpected"):
            DataCollectorAgent(store).collect([task], request={"kind": "test"})
        row = store.connection.execute(
            "SELECT status, finished_at FROM collection_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()

    assert row is not None
    assert row["status"] == "failed"
    assert row["finished_at"] is not None


def test_fred_task_builder_binds_each_series_id() -> None:
    class FakeFredClient:
        def get_series(self, series_id: str) -> dict[str, str]:
            return {"id": series_id}

        def get_observations(self, series_id: str, **_: object) -> list[dict[str, str]]:
            return [{"series_id": series_id}]

    tasks = fred_collection_tasks(FakeFredClient(), series_ids=["GDP", "FEDFUNDS"])

    assert tasks[0].fetch()["id"] == "GDP"
    assert tasks[2].fetch()["id"] == "FEDFUNDS"


def test_dart_historical_tasks_bind_year_and_report_code() -> None:
    class FakeDartClient:
        def get_company(self, corp_code: str) -> dict[str, str]:
            return {"corp_code": corp_code}

        def get_xbrl_taxonomy(self, statement_type: str) -> list[dict[str, str]]:
            return [{"statement_type": statement_type}]

        def get_financial_statements(self, **kwargs: object) -> list[dict[str, object]]:
            return [kwargs]

        def get_share_counts(self, **kwargs: object) -> list[dict[str, object]]:
            return [kwargs]

        def get_dividends(self, **kwargs: object) -> list[dict[str, object]]:
            return [kwargs]

        def get_capital_changes(self, **kwargs: object) -> list[dict[str, object]]:
            return [kwargs]

    tasks = dart_historical_collection_tasks(
        FakeDartClient(),
        corp_code="00126380",
        start_year=2024,
        end_year=2025,
        report_codes=("11011",),
    )
    financial_tasks = [task for task in tasks if task.dataset.startswith("financial-")]

    assert [task.dataset for task in financial_tasks] == [
        "financial-statements-2024-11011",
        "financial-statements-2025-11011",
    ]
    assert financial_tasks[0].fetch()["list"][0]["business_year"] == 2024
    assert financial_tasks[1].fetch()["list"][0]["business_year"] == 2025


def test_nhplug_history_task_binds_end_date() -> None:
    class FakeMarketClient:
        def get_domestic_period_prices(self, symbol: str, **kwargs: object) -> dict[str, object]:
            return {"symbol": symbol, **kwargs}

    task = nhplug_history_collection_tasks(
        FakeMarketClient(), symbol="005930", end_date="20260821", count=500
    )[0]

    assert task.dataset == "period-prices-20260821"
    assert task.fetch()["end_date"] == "20260821"
