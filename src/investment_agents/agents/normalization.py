"""Deterministic normalization and validation of collected source payloads."""

import calendar
import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from investment_agents.agents.concept_mapping import (
    build_dart_taxonomy_index,
    resolve_dart_concept,
    resolve_sec_concept,
)
from investment_agents.domain import (
    Company,
    DataSource,
    FinancialFact,
    MacroObservation,
    MarketBar,
    MarketQuote,
    Provenance,
)
from investment_agents.storage import RawPayloadRecord, SqliteStore

STATEMENT_NAMES = {
    "BS": "balance-sheet",
    "IS": "income-statement",
    "CIS": "comprehensive-income",
    "CF": "cash-flow",
    "SCE": "changes-in-equity",
}

DART_FISCAL_PERIODS = {
    "11013": ("Q1", 3),
    "11012": ("H1", 6),
    "11014": ("Q3YTD", 9),
    "11011": ("FY", 12),
}


class NormalizationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: DataSource
    records_written: int = Field(ge=0)
    issues: int = Field(ge=0)
    raw_payload_ids: list[int] = Field(default_factory=list)


class NormalizationReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    results: list[NormalizationResult]

    @property
    def records_written(self) -> int:
        return sum(result.records_written for result in self.results)

    @property
    def issues(self) -> int:
        return sum(result.issues for result in self.results)


class NormalizationAgent:
    """Convert source-specific JSON into validated, traceable domain records."""

    def __init__(self, store: SqliteStore) -> None:
        self._store = store

    def normalize_dart(
        self,
        *,
        corp_code: str,
        business_year: int,
        report_code: str = "11011",
    ) -> NormalizationResult:
        company_raw = self._require_raw("dart", "company", corp_code)
        dataset = f"financial-statements-{business_year}-{report_code}"
        facts_raw = self._store.latest_raw_record(
            source="dart", endpoint=dataset, entity_key=corp_code
        )
        if facts_raw is None and report_code == "11011":
            facts_raw = self._require_raw(
                "dart", f"financial-statements-{business_year}", corp_code
            )
        elif facts_raw is None:
            facts_raw = self._require_raw("dart", dataset, corp_code)
        company_payload = company_raw.payload
        company = Company(
            name=str(company_payload["corp_name"]),
            ticker=str(company_payload.get("stock_code") or "") or None,
            exchange="KRX",
            dart_corp_code=corp_code,
            currency="KRW",
        )
        fiscal_month = int(company_payload.get("acc_mt") or 12)
        fiscal_period, months = _dart_period(report_code)
        period_end = _fiscal_period_end(business_year, fiscal_month, months)
        duration_start = _month_end(business_year - 1, fiscal_month) + timedelta(days=1)
        taxonomy_index = self._dart_taxonomy_index()
        written = 0
        issues = 0
        normalized_facts: list[FinancialFact] = []
        for index, row in enumerate(facts_raw.payload.get("list", [])):
            record_key = str(row.get("rcept_no") or f"row-{index}")
            try:
                amount = _decimal(row.get("thstrm_amount"))
                resolution = resolve_dart_concept(
                    account_id=str(row.get("account_id") or "") or None,
                    account_name=str(row.get("account_nm") or "") or None,
                    taxonomy_index=taxonomy_index,
                )
                statement_code = str(row.get("sj_div") or "")
                known_at = _dart_filed_at(str(row.get("rcept_no") or ""), facts_raw)
                fact = FinancialFact(
                    company=company,
                    concept=resolution.canonical_concept,
                    source_concept=resolution.source_concept,
                    source_label=resolution.source_label,
                    mapping_status=resolution.mapping_status,
                    statement=STATEMENT_NAMES.get(statement_code, statement_code or None),
                    value=amount,
                    unit=str(row.get("currency") or company.currency),
                    period_start=None if statement_code == "BS" else duration_start,
                    period_end=period_end,
                    fiscal_year=business_year,
                    fiscal_period=fiscal_period,
                    is_consolidated=True,
                    provenance=Provenance(
                        source=DataSource.DART,
                        source_url=facts_raw.source_url,
                        source_record_id=_dart_record_id(row, index),
                        raw_payload_id=facts_raw.id,
                        retrieved_at=facts_raw.retrieved_at,
                        known_at=known_at,
                    ),
                )
                normalized_facts.append(fact)
                written += 1
            except (InvalidOperation, KeyError, TypeError, ValueError, ValidationError):
                issues += 1
                self._issue(
                    facts_raw,
                    record_key=record_key,
                    code="invalid-financial-fact",
                    detail="DART 재무 항목을 표준 숫자·기간으로 변환하지 못했습니다.",
                )
        written = self._store.replace_financial_facts(
            raw_payload_id=facts_raw.id,
            source=DataSource.DART.value,
            facts=normalized_facts,
        )
        return NormalizationResult(
            source=DataSource.DART,
            records_written=written,
            issues=issues,
            raw_payload_ids=[company_raw.id, facts_raw.id],
        )

    def normalize_fred(
        self,
        *,
        series_id: str,
        observations_dataset: str = "observations",
    ) -> NormalizationResult:
        metadata = self._require_raw("fred", "series", series_id)
        observations = self._require_raw("fred", observations_dataset, series_id)
        written = 0
        issues = 0
        for index, row in enumerate(observations.payload.get("observations", [])):
            record_key = str(row.get("date") or f"row-{index}")
            try:
                value = _decimal(row.get("value"))
                observed_on = date.fromisoformat(str(row["date"]))
                vintage_text = str(
                    observations.payload.get("vintage_date")
                    or row.get("realtime_start")
                    or row["date"]
                )
                known_at = _date_at_utc(vintage_text)
                observation = MacroObservation(
                    series_id=series_id,
                    observed_on=observed_on,
                    value=value,
                    unit=str(metadata.payload.get("units") or "unknown"),
                    frequency=str(metadata.payload.get("frequency") or "unknown"),
                    vintage_date=date.fromisoformat(vintage_text[:10]),
                    realtime_end=(
                        date.fromisoformat(str(row["realtime_end"])[:10])
                        if row.get("realtime_end")
                        else None
                    ),
                    provenance=Provenance(
                        source=DataSource.FRED,
                        source_url=observations.source_url,
                        source_record_id=(
                            f"{series_id}:{observed_on.isoformat()}:{vintage_text[:10]}"
                        ),
                        raw_payload_id=observations.id,
                        retrieved_at=observations.retrieved_at,
                        known_at=known_at,
                    ),
                )
                self._store.save_macro_observation(observation)
                written += 1
            except (InvalidOperation, KeyError, TypeError, ValueError, ValidationError):
                issues += 1
                self._issue(
                    observations,
                    record_key=record_key,
                    code="invalid-macro-observation",
                    detail="FRED 관측값이 결측이거나 숫자·날짜 형식이 아닙니다.",
                )
        return NormalizationResult(
            source=DataSource.FRED,
            records_written=written,
            issues=issues,
            raw_payload_ids=[metadata.id, observations.id],
        )

    def normalize_market(self, *, symbol: str, market: str = "KRX") -> NormalizationResult:
        raw = self._require_raw("market", "current-price", f"{market}:{symbol}")
        output = raw.payload.get("Output_0")
        if not isinstance(output, dict):
            self._issue(
                raw,
                record_key=symbol,
                code="missing-current-price",
                detail="NHPLUG 응답에 현재가 데이터가 없습니다.",
            )
            return NormalizationResult(
                source=DataSource.MARKET,
                records_written=0,
                issues=1,
                raw_payload_ids=[raw.id],
            )
        try:
            quote = MarketQuote(
                symbol=symbol,
                market=market,
                observed_at=raw.retrieved_at,
                price=_decimal(output.get("stck_prpr")),
                currency="KRW",
                change=_optional_decimal(output.get("prdy_vrss")),
                change_percent=_optional_decimal(output.get("prdy_ctrt")),
                volume=_optional_decimal(output.get("acml_vol")),
                provenance=Provenance(
                    source=DataSource.MARKET,
                    source_url=raw.source_url,
                    source_record_id=f"{market}:{symbol}:{raw.retrieved_at.isoformat()}",
                    raw_payload_id=raw.id,
                    retrieved_at=raw.retrieved_at,
                    known_at=raw.known_at,
                ),
            )
            self._store.save_market_quote(quote)
        except (InvalidOperation, TypeError, ValueError, ValidationError):
            self._issue(
                raw,
                record_key=symbol,
                code="invalid-market-quote",
                detail="NHPLUG 현재가를 표준 숫자 형식으로 변환하지 못했습니다.",
            )
            return NormalizationResult(
                source=DataSource.MARKET,
                records_written=0,
                issues=1,
                raw_payload_ids=[raw.id],
            )
        return NormalizationResult(
            source=DataSource.MARKET,
            records_written=1,
            issues=0,
            raw_payload_ids=[raw.id],
        )

    def normalize_market_history(
        self,
        *,
        symbol: str,
        end_date: str,
        market: str = "KRX",
    ) -> NormalizationResult:
        """Normalize NHPLUG daily bars without inventing an adjusted-close value."""

        raw = self._require_raw(
            "market", f"period-prices-{end_date}", f"{market}:{symbol}"
        )
        rows = raw.payload.get("Output_1")
        if not isinstance(rows, list):
            self._issue(
                raw,
                record_key=symbol,
                code="missing-period-prices",
                detail="NHPLUG 응답에 기간별 시세 배열이 없습니다.",
            )
            return NormalizationResult(
                source=DataSource.MARKET,
                records_written=0,
                issues=1,
                raw_payload_ids=[raw.id],
            )
        bars: list[MarketBar] = []
        issues = 0
        for index, row in enumerate(rows):
            record_key = str(row.get("bsop_date") or f"row-{index}")
            try:
                trading_date = date.fromisoformat(
                    f"{record_key[:4]}-{record_key[4:6]}-{record_key[6:8]}"
                )
                bars.append(
                    MarketBar(
                        symbol=symbol,
                        market=market,
                        trading_date=trading_date,
                        open=_decimal(row.get("stck_oprc")),
                        high=_decimal(row.get("stck_hgpr")),
                        low=_decimal(row.get("stck_lwpr")),
                        close=_decimal(row.get("stck_prpr")),
                        volume=_decimal(row.get("vol")),
                        trading_value=_optional_decimal(row.get("tr_pbmn")),
                        reference_price=_optional_decimal(row.get("stck_sdpr")),
                        adjusted_close=None,
                        volume_adjustment_ratio=_optional_decimal(row.get("vol_prtt_rate")),
                        ex_rights_code=str(row.get("flng_cls_code") or "") or None,
                        face_value_change_code=(
                            str(row.get("fcam_mod_cls_code") or "") or None
                        ),
                        currency="KRW",
                        provenance=Provenance(
                            source=DataSource.MARKET,
                            source_url=raw.source_url,
                            source_record_id=f"{market}:{symbol}:{record_key}",
                            raw_payload_id=raw.id,
                            retrieved_at=raw.retrieved_at,
                            known_at=raw.known_at,
                        ),
                    )
                )
            except (InvalidOperation, TypeError, ValueError, ValidationError):
                issues += 1
                self._issue(
                    raw,
                    record_key=record_key,
                    code="invalid-market-bar",
                    detail="NHPLUG 기간별 시세를 OHLCV 형식으로 변환하지 못했습니다.",
                )
        written = self._store.replace_market_bars(raw_payload_id=raw.id, bars=bars)
        return NormalizationResult(
            source=DataSource.MARKET,
            records_written=written,
            issues=issues,
            raw_payload_ids=[raw.id],
        )

    def normalize_sec(self, *, cik: str) -> NormalizationResult:
        normalized_cik = str(cik).zfill(10)
        raw = self._require_raw("sec", "company-facts", normalized_cik)
        company = Company(
            name=str(raw.payload.get("entityName") or normalized_cik),
            cik=normalized_cik,
            currency="USD",
        )
        written = 0
        issues = 0
        normalized_facts: list[FinancialFact] = []
        facts = raw.payload.get("facts", {})
        for taxonomy, concepts in facts.items():
            if not isinstance(concepts, dict):
                continue
            for concept_name, concept_data in concepts.items():
                units = concept_data.get("units", {}) if isinstance(concept_data, dict) else {}
                for unit, rows in units.items():
                    for index, row in enumerate(rows):
                        if row.get("form") not in {"10-K", "10-Q", "20-F", "40-F"}:
                            continue
                        record_key = str(row.get("accn") or f"{concept_name}-{index}")
                        try:
                            resolution = resolve_sec_concept(
                                taxonomy=str(taxonomy),
                                concept_name=str(concept_name),
                                label=(
                                    str(concept_data.get("label"))
                                    if isinstance(concept_data, dict)
                                    and concept_data.get("label")
                                    else None
                                ),
                            )
                            fact = FinancialFact(
                                company=company,
                                concept=resolution.canonical_concept,
                                source_concept=resolution.source_concept,
                                source_label=resolution.source_label,
                                mapping_status=resolution.mapping_status,
                                value=_decimal(row.get("val")),
                                unit=str(unit),
                                period_start=(
                                    date.fromisoformat(str(row["start"]))
                                    if row.get("start")
                                    else None
                                ),
                                period_end=date.fromisoformat(str(row["end"])),
                                fiscal_year=int(row["fy"]) if row.get("fy") else None,
                                fiscal_period=str(row.get("fp") or "") or None,
                                provenance=Provenance(
                                    source=DataSource.SEC,
                                    source_url=raw.source_url,
                                    source_record_id=_sec_record_id(
                                        resolution.source_concept, unit, row
                                    ),
                                    raw_payload_id=raw.id,
                                    retrieved_at=raw.retrieved_at,
                                    known_at=_date_at_utc(str(row["filed"])),
                                ),
                            )
                            normalized_facts.append(fact)
                            written += 1
                        except (
                            InvalidOperation,
                            KeyError,
                            TypeError,
                            ValueError,
                            ValidationError,
                        ):
                            issues += 1
                            self._issue(
                                raw,
                                record_key=record_key,
                                code="invalid-sec-fact",
                                detail="SEC XBRL 항목을 표준 숫자·기간으로 변환하지 못했습니다.",
                            )
        written = self._store.replace_financial_facts(
            raw_payload_id=raw.id,
            source=DataSource.SEC.value,
            facts=normalized_facts,
        )
        return NormalizationResult(
            source=DataSource.SEC,
            records_written=written,
            issues=issues,
            raw_payload_ids=[raw.id],
        )

    def _require_raw(self, source: str, endpoint: str, entity_key: str) -> RawPayloadRecord:
        raw = self._store.latest_raw_record(
            source=source,
            endpoint=endpoint,
            entity_key=entity_key,
        )
        if raw is None:
            raise ValueError(f"수집된 원본이 없습니다: {source}:{endpoint}:{entity_key}")
        return raw

    def _dart_taxonomy_index(self) -> dict[str, dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        for statement_type in ("BS1", "IS1", "CIS1", "CF1", "SCE1"):
            raw = self._store.latest_raw_record(
                source="dart",
                endpoint=f"xbrl-taxonomy-{statement_type}",
                entity_key=statement_type,
            )
            if raw is not None:
                payloads.append(raw.payload)
        return build_dart_taxonomy_index(payloads)

    def _issue(
        self,
        raw: RawPayloadRecord,
        *,
        record_key: str,
        code: str,
        detail: str,
    ) -> None:
        self._store.save_normalization_issue(
            raw_payload_id=raw.id,
            source=raw.source,
            record_key=record_key,
            code=code,
            detail=detail,
        )


def _decimal(value: Any) -> Decimal:
    if value is None:
        raise ValueError("missing numeric value")
    text = str(value).strip().replace(",", "")
    if not text or text == ".":
        raise ValueError("missing numeric value")
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    return Decimal(text)


def _optional_decimal(value: Any) -> Decimal | None:
    if value in (None, "", "."):
        return None
    return _decimal(value)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _dart_period(report_code: str) -> tuple[str, int]:
    try:
        return DART_FISCAL_PERIODS[report_code]
    except KeyError as exc:
        raise ValueError(f"unsupported DART report code: {report_code}") from exc


def _fiscal_period_end(business_year: int, fiscal_month: int, months: int) -> date:
    fiscal_start = _month_end(business_year - 1, fiscal_month) + timedelta(days=1)
    month_index = fiscal_start.month - 1 + months
    end_year = fiscal_start.year + month_index // 12
    end_month = month_index % 12 + 1
    return date(end_year, end_month, 1) - timedelta(days=1)


def _date_at_utc(value: str) -> datetime:
    return datetime.combine(date.fromisoformat(value[:10]), time.min, UTC)


def _dart_filed_at(receipt_no: str, raw: RawPayloadRecord) -> datetime:
    if len(receipt_no) >= 8 and receipt_no[:8].isdigit():
        return datetime.strptime(receipt_no[:8], "%Y%m%d").replace(tzinfo=UTC)
    return raw.known_at


def _dart_record_id(row: dict[str, Any], index: int) -> str:
    digest = hashlib.sha256(
        json.dumps(
            row,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()[:16]
    return f"{row.get('rcept_no', f'row-{index}')}:{digest}"


def _sec_record_id(source_concept: str, unit: str, row: dict[str, Any]) -> str:
    identity = {
        "accn": row.get("accn"),
        "concept": source_concept,
        "end": row.get("end"),
        "frame": row.get("frame"),
        "start": row.get("start"),
        "unit": unit,
        "val": row.get("val"),
    }
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return f"{row.get('accn', 'unknown')}:{digest}"
