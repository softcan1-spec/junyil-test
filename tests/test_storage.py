from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from investment_agents.domain import Company, DataSource, FinancialFact, Provenance
from investment_agents.storage import SqliteStore


def test_raw_payload_is_deduplicated_and_retrievable(tmp_path) -> None:
    database = tmp_path / "test.db"
    known_at = datetime(2026, 8, 15, tzinfo=UTC)
    payload = {"name": "삼성전자", "value": 1}

    with SqliteStore(database) as store:
        first_id = store.save_raw_payload(
            source="dart",
            endpoint="company",
            entity_key="00126380",
            payload=payload,
            source_url="https://opendart.fss.or.kr/api/company.json",
            known_at=known_at,
        )
        second_id = store.save_raw_payload(
            source="dart",
            endpoint="company",
            entity_key="00126380",
            payload={"value": 1, "name": "삼성전자"},
            source_url="https://opendart.fss.or.kr/api/company.json",
            known_at=known_at,
        )
        latest = store.latest_raw_payload(
            source="dart",
            endpoint="company",
            entity_key="00126380",
        )

    assert first_id == second_id
    assert latest == payload


def test_raw_payload_deduplication_does_not_reuse_unrelated_lastrowid(tmp_path) -> None:
    known_at = datetime(2026, 8, 21, tzinfo=UTC)
    payload = {"id": "GDP", "value": "1"}
    with SqliteStore(tmp_path / "test.db") as store:
        original_id = store.save_raw_payload(
            source="fred",
            endpoint="series",
            entity_key="GDP",
            payload=payload,
            source_url="https://api.stlouisfed.org/fred/series",
            known_at=known_at,
        )
        store.start_collection_run({"kind": "intervening-insert"})
        duplicate_id = store.save_raw_payload(
            source="fred",
            endpoint="series",
            entity_key="GDP",
            payload=payload,
            source_url="https://api.stlouisfed.org/fred/series",
            known_at=known_at,
        )

    assert duplicate_id == original_id


def test_financial_fact_preserves_decimal_and_is_deduplicated(tmp_path) -> None:
    database = tmp_path / "test.db"
    provenance = Provenance(
        source=DataSource.SEC,
        source_url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
        source_record_id="acc-1",
        retrieved_at=datetime(2026, 8, 15, tzinfo=UTC),
        known_at=datetime(2026, 8, 1, tzinfo=UTC),
    )
    fact = FinancialFact(
        company=Company(name="Apple Inc.", ticker="AAPL", cik="0000320193"),
        concept="Revenue",
        value=Decimal("1234567890.01"),
        unit="USD",
        period_start=date(2025, 10, 1),
        period_end=date(2026, 6, 30),
        fiscal_year=2026,
        fiscal_period="Q3",
        is_consolidated=True,
        provenance=provenance,
    )

    with SqliteStore(database) as store:
        first_id = store.save_financial_fact(fact)
        second_id = store.save_financial_fact(fact)
        row = store.connection.execute(
            "SELECT value FROM financial_facts WHERE id = ?", (first_id,)
        ).fetchone()

    assert first_id == second_id
    assert row is not None
    assert row["value"] == "1234567890.01"


def test_collection_run_requires_valid_terminal_state(tmp_path) -> None:
    with SqliteStore(tmp_path / "test.db") as store:
        run_id = store.start_collection_run({"kind": "test"})
        with pytest.raises(ValueError, match="invalid"):
            store.finish_collection_run(run_id, status="unknown")
