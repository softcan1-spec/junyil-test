"""Canonical contracts passed between collectors and analysis agents."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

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
    raw_payload_id: int | None = Field(default=None, gt=0)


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
    source_concept: str | None = None
    source_label: str | None = None
    mapping_status: Literal[
        "canonical",
        "official-taxonomy",
        "standard-unverified",
        "custom",
        "unmapped",
    ] = "unmapped"
    statement: str | None = None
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


class MacroObservation(BaseModel):
    """A numeric macroeconomic observation with vintage-aware provenance."""

    model_config = ConfigDict(frozen=True)

    series_id: str = Field(min_length=1)
    observed_on: date
    value: Decimal
    unit: str = Field(min_length=1)
    frequency: str = Field(min_length=1)
    vintage_date: date | None = None
    realtime_end: date | None = None
    provenance: Provenance


class MarketQuote(BaseModel):
    """A point-in-time market quote linked back to an immutable raw payload."""

    model_config = ConfigDict(frozen=True)

    symbol: str = Field(pattern=r"^\d{6}$")
    market: str = Field(min_length=1, max_length=10)
    observed_at: datetime
    price: Decimal = Field(ge=0)
    currency: str = Field(default="KRW", min_length=3, max_length=3)
    change: Decimal | None = None
    change_percent: Decimal | None = None
    volume: Decimal | None = Field(default=None, ge=0)
    provenance: Provenance


class MarketBar(BaseModel):
    """A historical OHLCV bar with explicit corporate-action indicators."""

    model_config = ConfigDict(frozen=True)

    symbol: str = Field(pattern=r"^\d{6}$")
    market: str = Field(min_length=1, max_length=10)
    trading_date: date
    open: Decimal = Field(ge=0)
    high: Decimal = Field(ge=0)
    low: Decimal = Field(ge=0)
    close: Decimal = Field(ge=0)
    volume: Decimal = Field(ge=0)
    trading_value: Decimal | None = Field(default=None, ge=0)
    reference_price: Decimal | None = Field(default=None, ge=0)
    adjusted_close: Decimal | None = Field(default=None, ge=0)
    volume_adjustment_ratio: Decimal | None = Field(default=None, ge=0)
    ex_rights_code: str | None = None
    face_value_change_code: str | None = None
    currency: str = Field(default="KRW", min_length=3, max_length=3)
    provenance: Provenance

    @model_validator(mode="after")
    def prices_must_be_consistent(self) -> "MarketBar":
        if self.high < max(self.open, self.low, self.close):
            raise ValueError("high must be greater than or equal to open, low, and close")
        if self.low > min(self.open, self.high, self.close):
            raise ValueError("low must be less than or equal to open, high, and close")
        return self
