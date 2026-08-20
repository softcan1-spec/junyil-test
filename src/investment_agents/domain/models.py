"""Canonical contracts passed between collectors and analysis agents."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class DataSource(StrEnum):
    SEC = "sec"
    DART = "dart"
    FRED = "fred"
    MARKET = "market"


class Provenance(BaseModel):
    """Where a value came from and when it became available to the system."""

    model_config = ConfigDict(frozen=True)

    source: DataSource
    source_url: HttpUrl
    retrieved_at: datetime
    known_at: datetime
    source_record_id: str | None = None


class Company(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    ticker: str | None = None
    exchange: str | None = None
    cik: str | None = Field(default=None, pattern=r"^\d{10}$")
    dart_corp_code: str | None = Field(default=None, pattern=r"^\d{8}$")
    currency: str = Field(default="USD", min_length=3, max_length=3)

    @model_validator(mode="after")
    def require_regulatory_identifier(self) -> "Company":
        if not self.cik and not self.dart_corp_code:
            raise ValueError("Company requires at least one of cik or dart_corp_code")
        return self


class Filing(BaseModel):
    model_config = ConfigDict(frozen=True)

    company: Company
    filing_type: str
    filed_at: date
    period_end: date
    accession_number: str | None = None
    report_code: str | None = None
    provenance: Provenance


class FinancialFact(BaseModel):
    """A normalized financial value with period and source traceability."""

    model_config = ConfigDict(frozen=True)

    company: Company
    concept: str = Field(min_length=1)
    value: Decimal
    unit: str = Field(min_length=1)
    period_start: date | None = None
    period_end: date
    fiscal_year: int | None = None
    fiscal_period: str | None = None
    is_consolidated: bool | None = None
    provenance: Provenance

    @model_validator(mode="after")
    def period_must_be_ordered(self) -> "FinancialFact":
        if self.period_start and self.period_start > self.period_end:
            raise ValueError("period_start must not be after period_end")
        return self
