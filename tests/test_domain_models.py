from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from investment_agents.domain import Company, DataSource, FinancialFact, Provenance


def test_financial_fact_preserves_source_and_known_time() -> None:
    company = Company(name="Example Corp", ticker="EXM", cik="0000123456")
    provenance = Provenance(
        source=DataSource.SEC,
        source_url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000123456.json",
        retrieved_at=datetime(2026, 8, 15, tzinfo=UTC),
        known_at=datetime(2026, 2, 15, tzinfo=UTC),
    )

    fact = FinancialFact(
        company=company,
        concept="Revenue",
        value=Decimal(1250000000),
        unit="USD",
        period_start=date(2025, 1, 1),
        period_end=date(2025, 12, 31),
        fiscal_year=2025,
        fiscal_period="FY",
        provenance=provenance,
    )

    assert fact.value == Decimal(1250000000)
    assert fact.provenance.known_at < fact.provenance.retrieved_at


def test_company_requires_regulatory_identifier() -> None:
    with pytest.raises(ValidationError, match="at least one"):
        Company(name="Unidentified Corp", ticker="NONE")


def test_financial_fact_rejects_reversed_period() -> None:
    company = Company(name="Example Corp", cik="0000123456")
    provenance = Provenance(
        source=DataSource.SEC,
        source_url="https://data.sec.gov/example.json",
        retrieved_at=datetime(2026, 8, 15, tzinfo=UTC),
        known_at=datetime(2026, 2, 15, tzinfo=UTC),
    )

    with pytest.raises(ValidationError, match="period_start"):
        FinancialFact(
            company=company,
            concept="Revenue",
            value=Decimal(1),
            unit="USD",
            period_start=date(2026, 1, 1),
            period_end=date(2025, 12, 31),
            provenance=provenance,
        )
