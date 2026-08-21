"""Auditable orchestration for collecting immutable source payloads."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from investment_agents.connectors import (
    DartApiError,
    DartClient,
    FredApiError,
    FredClient,
    NhplugApiError,
    NhplugMarketClient,
    SecApiError,
    SecClient,
    SecFinancialStatementDatasetClient,
)
from investment_agents.domain import DataSource
from investment_agents.storage import SqliteStore


class CollectionItemStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class CollectionRunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class CollectionItemResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: DataSource
    dataset: str
    entity_key: str
    status: CollectionItemStatus
    raw_payload_id: int | None = None
    error_type: str | None = None


class CollectionReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: int
    started_at: datetime
    finished_at: datetime
    status: CollectionRunStatus
    items: list[CollectionItemResult] = Field(default_factory=list)

    @property
    def succeeded(self) -> int:
        return sum(item.status == CollectionItemStatus.SUCCEEDED for item in self.items)

    @property
    def failed(self) -> int:
        return sum(item.status == CollectionItemStatus.FAILED for item in self.items)


@dataclass(frozen=True)
class CollectionTask:
    """One credential-free fetch instruction for the collector."""

    source: DataSource
    dataset: str
    entity_key: str
    source_url: str
    fetch: Callable[[], dict[str, Any]]


class DataCollectorAgent:
    """Run independent fetches, preserve raw data, and isolate partial failures."""

    def __init__(self, store: SqliteStore) -> None:
        self._store = store

    def collect(
        self,
        tasks: Sequence[CollectionTask],
        *,
        request: dict[str, Any],
    ) -> CollectionReport:
        if not tasks:
            raise ValueError("at least one collection task is required")
        self._validate_unique_tasks(tasks)

        started_at = datetime.now(UTC)
        run_id = self._store.start_collection_run(request, started_at=started_at)
        try:
            results = [self._execute_task(run_id, task) for task in tasks]
        except Exception:
            self._store.finish_collection_run(run_id, status=CollectionRunStatus.FAILED.value)
            raise
        finished_at = datetime.now(UTC)
        status = self._run_status(results)
        self._store.finish_collection_run(run_id, status=status.value, finished_at=finished_at)
        return CollectionReport(
            run_id=run_id,
            started_at=started_at,
            finished_at=finished_at,
            status=status,
            items=results,
        )

    def _execute_task(self, run_id: int, task: CollectionTask) -> CollectionItemResult:
        try:
            payload = task.fetch()
            if not isinstance(payload, dict):
                raise TypeError("collector payload must be a dictionary")
            retrieved_at = datetime.now(UTC)
            raw_payload_id = self._store.save_raw_payload(
                source=task.source.value,
                endpoint=task.dataset,
                entity_key=task.entity_key,
                payload=payload,
                source_url=task.source_url,
                known_at=retrieved_at,
                retrieved_at=retrieved_at,
            )
            self._store.save_collection_item(
                run_id=run_id,
                source=task.source.value,
                dataset=task.dataset,
                entity_key=task.entity_key,
                status=CollectionItemStatus.SUCCEEDED.value,
                raw_payload_id=raw_payload_id,
            )
            return CollectionItemResult(
                source=task.source,
                dataset=task.dataset,
                entity_key=task.entity_key,
                status=CollectionItemStatus.SUCCEEDED,
                raw_payload_id=raw_payload_id,
            )
        except (
            DartApiError,
            FredApiError,
            NhplugApiError,
            SecApiError,
            TypeError,
            ValueError,
        ) as exc:
            error_type = type(exc).__name__
            self._store.save_collection_item(
                run_id=run_id,
                source=task.source.value,
                dataset=task.dataset,
                entity_key=task.entity_key,
                status=CollectionItemStatus.FAILED.value,
                error_type=error_type,
            )
            return CollectionItemResult(
                source=task.source,
                dataset=task.dataset,
                entity_key=task.entity_key,
                status=CollectionItemStatus.FAILED,
                error_type=error_type,
            )

    @staticmethod
    def _validate_unique_tasks(tasks: Sequence[CollectionTask]) -> None:
        identities = [(task.source, task.dataset, task.entity_key) for task in tasks]
        if len(identities) != len(set(identities)):
            raise ValueError("collection tasks must be unique within a run")

    @staticmethod
    def _run_status(results: Sequence[CollectionItemResult]) -> CollectionRunStatus:
        success_count = sum(result.status == CollectionItemStatus.SUCCEEDED for result in results)
        if success_count == len(results):
            return CollectionRunStatus.SUCCEEDED
        if success_count:
            return CollectionRunStatus.PARTIAL
        return CollectionRunStatus.FAILED


def dart_collection_tasks(
    client: DartClient,
    *,
    corp_code: str,
    business_year: int,
    begin_date: str,
    end_date: str,
) -> list[CollectionTask]:
    """Build OpenDART company, filing, and annual-statement fetches."""

    base_url = "https://opendart.fss.or.kr/api/"
    tasks = [
        CollectionTask(
            source=DataSource.DART,
            dataset="company",
            entity_key=corp_code,
            source_url=f"{base_url}company.json",
            fetch=lambda: client.get_company(corp_code),
        ),
        CollectionTask(
            source=DataSource.DART,
            dataset="filings",
            entity_key=corp_code,
            source_url=f"{base_url}list.json",
            fetch=lambda: {
                "list": client.list_filings(
                    corp_code=corp_code,
                    begin_date=begin_date,
                    end_date=end_date,
                )
            },
        ),
        CollectionTask(
            source=DataSource.DART,
            dataset=f"financial-statements-{business_year}",
            entity_key=corp_code,
            source_url=f"{base_url}fnlttSinglAcntAll.json",
            fetch=lambda: {
                "list": client.get_financial_statements(
                    corp_code=corp_code,
                    business_year=business_year,
                )
            },
        ),
    ]
    for statement_type in ("BS1", "IS1", "CIS1", "CF1", "SCE1"):
        tasks.append(
            CollectionTask(
                source=DataSource.DART,
                dataset=f"xbrl-taxonomy-{statement_type}",
                entity_key=statement_type,
                source_url=f"{base_url}xbrlTaxonomy.json",
                fetch=lambda statement_type=statement_type: {
                    "list": client.get_xbrl_taxonomy(statement_type)
                },
            )
        )
    return tasks


def dart_historical_collection_tasks(
    client: DartClient,
    *,
    corp_code: str,
    start_year: int,
    end_year: int,
    report_codes: Sequence[str] = ("11013", "11012", "11014", "11011"),
) -> list[CollectionTask]:
    """Build 5–10 year annual/interim statements and shareholder-data fetches."""

    if start_year > end_year:
        raise ValueError("start_year must not be after end_year")
    if start_year < 2015:
        raise ValueError("OpenDART periodic data is available from 2015")
    if not report_codes:
        raise ValueError("at least one report code is required")
    base_url = "https://opendart.fss.or.kr/api/"
    tasks: list[CollectionTask] = [
        CollectionTask(
            source=DataSource.DART,
            dataset="company",
            entity_key=corp_code,
            source_url=f"{base_url}company.json",
            fetch=lambda: client.get_company(corp_code),
        )
    ]
    for statement_type in ("BS1", "IS1", "CIS1", "CF1", "SCE1"):
        tasks.append(
            CollectionTask(
                source=DataSource.DART,
                dataset=f"xbrl-taxonomy-{statement_type}",
                entity_key=statement_type,
                source_url=f"{base_url}xbrlTaxonomy.json",
                fetch=lambda statement_type=statement_type: {
                    "list": client.get_xbrl_taxonomy(statement_type)
                },
            )
        )
    for year in range(start_year, end_year + 1):
        for report_code in report_codes:
            suffix = f"{year}-{report_code}"
            tasks.extend(
                [
                    CollectionTask(
                        source=DataSource.DART,
                        dataset=f"financial-statements-{suffix}",
                        entity_key=corp_code,
                        source_url=f"{base_url}fnlttSinglAcntAll.json",
                        fetch=lambda year=year, report_code=report_code: {
                            "report_code": report_code,
                            "list": client.get_financial_statements(
                                corp_code=corp_code,
                                business_year=year,
                                report_code=report_code,
                            ),
                        },
                    ),
                    CollectionTask(
                        source=DataSource.DART,
                        dataset=f"share-counts-{suffix}",
                        entity_key=corp_code,
                        source_url=f"{base_url}stockTotqySttus.json",
                        fetch=lambda year=year, report_code=report_code: {
                            "report_code": report_code,
                            "list": client.get_share_counts(
                                corp_code=corp_code,
                                business_year=year,
                                report_code=report_code,
                            ),
                        },
                    ),
                    CollectionTask(
                        source=DataSource.DART,
                        dataset=f"dividends-{suffix}",
                        entity_key=corp_code,
                        source_url=f"{base_url}alotMatter.json",
                        fetch=lambda year=year, report_code=report_code: {
                            "report_code": report_code,
                            "list": client.get_dividends(
                                corp_code=corp_code,
                                business_year=year,
                                report_code=report_code,
                            ),
                        },
                    ),
                    CollectionTask(
                        source=DataSource.DART,
                        dataset=f"capital-changes-{suffix}",
                        entity_key=corp_code,
                        source_url=f"{base_url}irdsSttus.json",
                        fetch=lambda year=year, report_code=report_code: {
                            "report_code": report_code,
                            "list": client.get_capital_changes(
                                corp_code=corp_code,
                                business_year=year,
                                report_code=report_code,
                            ),
                        },
                    ),
                ]
            )
    return tasks


def fred_collection_tasks(client: FredClient, *, series_ids: Sequence[str]) -> list[CollectionTask]:
    """Build metadata and complete latest-vintage fetches for FRED series."""

    tasks: list[CollectionTask] = []
    for series_id in series_ids:
        tasks.extend(
            [
                CollectionTask(
                    source=DataSource.FRED,
                    dataset="series",
                    entity_key=series_id,
                    source_url="https://api.stlouisfed.org/fred/series",
                    fetch=lambda series_id=series_id: client.get_series(series_id),
                ),
                CollectionTask(
                    source=DataSource.FRED,
                    dataset="observations",
                    entity_key=series_id,
                    source_url="https://api.stlouisfed.org/fred/series/observations",
                    fetch=lambda series_id=series_id: {
                        "observations": client.get_observations(
                            series_id,
                            sort_order="asc",
                        )
                    },
                ),
            ]
        )
    return tasks


def alfred_collection_tasks(
    client: FredClient,
    *,
    series_ids: Sequence[str],
    vintage_date: str,
    observation_start: str | None = None,
    observation_end: str | None = None,
) -> list[CollectionTask]:
    """Build point-in-time ALFRED snapshots as known on one vintage date."""

    tasks: list[CollectionTask] = []
    dataset = f"alfred-observations-{vintage_date}"
    for series_id in series_ids:
        tasks.extend(
            [
                CollectionTask(
                    source=DataSource.FRED,
                    dataset="series",
                    entity_key=series_id,
                    source_url="https://api.stlouisfed.org/fred/series",
                    fetch=lambda series_id=series_id: client.get_series(series_id),
                ),
                CollectionTask(
                    source=DataSource.FRED,
                    dataset=dataset,
                    entity_key=series_id,
                    source_url="https://api.stlouisfed.org/fred/series/observations",
                    fetch=lambda series_id=series_id: {
                        "mode": "alfred-point-in-time",
                        "vintage_date": vintage_date,
                        "observations": client.get_observations(
                            series_id,
                            observation_start=observation_start,
                            observation_end=observation_end,
                            vintage_dates=[vintage_date],
                            output_type=1,
                            sort_order="asc",
                        ),
                    },
                ),
            ]
        )
    return tasks


def nhplug_collection_tasks(
    client: NhplugMarketClient,
    *,
    symbol: str,
    market: str = "KRX",
) -> list[CollectionTask]:
    """Build one read-only current-price fetch."""

    return [
        CollectionTask(
            source=DataSource.MARKET,
            dataset="current-price",
            entity_key=f"{market}:{symbol}",
            source_url="https://api.nhplug.com:8443/krstock/quote/v1/currentPrice",
            fetch=lambda: client.get_domestic_current_price(symbol, market=market),
        )
    ]


def nhplug_history_collection_tasks(
    client: NhplugMarketClient,
    *,
    symbol: str,
    end_date: str,
    count: int = 2500,
    market: str = "KRX",
) -> list[CollectionTask]:
    """Build one read-only daily OHLCV/corporate-action indicator fetch."""

    return [
        CollectionTask(
            source=DataSource.MARKET,
            dataset=f"period-prices-{end_date}",
            entity_key=f"{market}:{symbol}",
            source_url="https://api.nhplug.com:8443/krstock/quote/v1/period",
            fetch=lambda: client.get_domestic_period_prices(
                symbol,
                market=market,
                end_date=end_date,
                count=count,
                interval="1",
            ),
        )
    ]


def sec_collection_tasks(client: SecClient, *, cik: str) -> list[CollectionTask]:
    """Build SEC submissions and XBRL company-facts fetches."""

    normalized_cik = client.normalize_cik(cik)
    return [
        CollectionTask(
            source=DataSource.SEC,
            dataset="submissions",
            entity_key=normalized_cik,
            source_url=f"https://data.sec.gov/submissions/CIK{normalized_cik}.json",
            fetch=lambda: client.get_submissions(normalized_cik),
        ),
        CollectionTask(
            source=DataSource.SEC,
            dataset="company-facts",
            entity_key=normalized_cik,
            source_url=(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{normalized_cik}.json"),
            fetch=lambda: client.get_company_facts(normalized_cik),
        ),
    ]


def sec_dataset_collection_tasks(
    client: SecFinancialStatementDatasetClient,
    *,
    cik: str,
    year: int,
    quarter: int,
) -> list[CollectionTask]:
    """Build a filtered official SEC quarterly dataset fetch for one filer."""

    normalized_cik = SecClient.normalize_cik(cik)
    dataset = f"financial-statement-dataset-{year}q{quarter}"
    source_url = (
        "https://www.sec.gov/files/dera/data/financial-statement-data-sets/"
        f"{year}q{quarter}.zip"
    )
    return [
        CollectionTask(
            source=DataSource.SEC,
            dataset=dataset,
            entity_key=normalized_cik,
            source_url=source_url,
            fetch=lambda: client.get_company_dataset(
                year=year,
                quarter=quarter,
                cik=normalized_cik,
            ),
        )
    ]
