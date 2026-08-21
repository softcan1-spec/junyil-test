"""Reconcile normalized SEC Company Facts with the official quarterly data set."""

from collections import Counter
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict, Field

from investment_agents.storage import SqliteStore


class SecReconciliationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    cik: str
    year: int
    quarter: int
    normalized_facts: int = Field(ge=0)
    official_facts: int = Field(ge=0)
    matched_facts: int = Field(ge=0)
    normalized_only: int = Field(ge=0)
    official_only: int = Field(ge=0)

    @property
    def coverage(self) -> float:
        if self.normalized_facts == 0:
            return 0.0
        return self.matched_facts / self.normalized_facts


class SecDatasetReconciliationAgent:
    """Compare identical accession/tag/period/unit/value facts from two SEC products."""

    def __init__(self, store: SqliteStore) -> None:
        self._store = store

    def reconcile(self, *, cik: str, year: int, quarter: int) -> SecReconciliationResult:
        normalized_cik = str(cik).zfill(10)
        endpoint = f"financial-statement-dataset-{year}q{quarter}"
        raw = self._store.latest_raw_record(
            source="sec",
            endpoint=endpoint,
            entity_key=normalized_cik,
        )
        if raw is None:
            raise ValueError(f"수집된 SEC 공식 데이터셋이 없습니다: {endpoint}:{normalized_cik}")

        accessions = {
            str(row.get("adsh") or "")
            for row in raw.payload.get("sub", [])
            if isinstance(row, dict)
        }
        normalized = Counter()
        rows = self._store.connection.execute(
            """
            SELECT source_record_id, source_concept, period_end, unit, value
            FROM financial_facts
            WHERE company_key = ? AND source = 'sec'
            """,
            (f"cik:{normalized_cik}",),
        ).fetchall()
        for row in rows:
            record_id = str(row["source_record_id"] or "")
            accession = record_id.split(":", 1)[0]
            if accession not in accessions:
                continue
            source_concept = str(row["source_concept"] or "")
            tag = source_concept.split("_", 1)[-1]
            try:
                key = (
                    accession,
                    tag,
                    str(row["period_end"])[:7],
                    _comparison_unit(tag, str(row["unit"])),
                    _comparison_value(row["value"]),
                )
            except InvalidOperation:
                continue
            normalized[key] += 1

        official = Counter()
        for row in raw.payload.get("num", []):
            if not isinstance(row, dict):
                continue
            if str(row.get("segments") or "").strip() or str(row.get("coreg") or "").strip():
                continue
            try:
                ddate = str(row["ddate"])
                key = (
                    str(row["adsh"]),
                    str(row["tag"]),
                    f"{ddate[:4]}-{ddate[4:6]}",
                    _comparison_unit(str(row["tag"]), str(row["uom"])),
                    _comparison_value(row["value"]),
                )
            except (InvalidOperation, KeyError):
                continue
            official[key] += 1

        matched = normalized & official
        matched_count = sum(matched.values())
        normalized_count = sum(normalized.values())
        official_count = sum(official.values())
        return SecReconciliationResult(
            cik=normalized_cik,
            year=year,
            quarter=quarter,
            normalized_facts=normalized_count,
            official_facts=official_count,
            matched_facts=matched_count,
            normalized_only=normalized_count - matched_count,
            official_only=official_count - matched_count,
        )


def _comparison_unit(tag: str, unit: str) -> str:
    """Align SEC NUM's monetary per-share convention with Company Facts."""

    if "PerShare" in tag and "/" not in unit:
        return f"{unit}/shares"
    return unit


def _comparison_value(value: object) -> Decimal:
    """Compare at NUM's documented four-decimal precision."""

    return Decimal(str(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
