"""SQLite persistence for immutable source payloads and normalized facts."""

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from investment_agents.domain import FinancialFact, MacroObservation, MarketQuote


@dataclass(frozen=True)
class RawPayloadRecord:
    id: int
    source: str
    endpoint: str
    entity_key: str
    retrieved_at: datetime
    known_at: datetime
    source_url: str
    payload: dict[str, Any]


class SqliteStore:
    """Small local store designed for an auditable collector MVP."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("SqliteStore is not open")
        return self._connection

    def open(self) -> None:
        if self._connection is not None:
            return
        self._connection = sqlite3.connect(self.database_path)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._create_schema()

    def close(self) -> None:
        if self._connection is None:
            return
        self._connection.close()
        self._connection = None

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS raw_payloads (
                id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                retrieved_at TEXT NOT NULL,
                known_at TEXT NOT NULL,
                source_url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(source, endpoint, entity_key, content_hash)
            );

            CREATE INDEX IF NOT EXISTS idx_raw_payload_lookup
                ON raw_payloads(source, endpoint, entity_key, retrieved_at DESC);

            CREATE TABLE IF NOT EXISTS collection_runs (
                id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                request_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS collection_items (
                id INTEGER PRIMARY KEY,
                run_id INTEGER NOT NULL REFERENCES collection_runs(id),
                source TEXT NOT NULL,
                dataset TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                status TEXT NOT NULL,
                raw_payload_id INTEGER REFERENCES raw_payloads(id),
                error_type TEXT,
                UNIQUE(run_id, source, dataset, entity_key)
            );

            CREATE INDEX IF NOT EXISTS idx_collection_items_run
                ON collection_items(run_id, status);

            CREATE TABLE IF NOT EXISTS financial_facts (
                id INTEGER PRIMARY KEY,
                company_key TEXT NOT NULL,
                concept TEXT NOT NULL,
                source_concept TEXT,
                statement TEXT,
                value TEXT NOT NULL,
                unit TEXT NOT NULL,
                period_start TEXT,
                period_end TEXT NOT NULL,
                fiscal_year INTEGER,
                fiscal_period TEXT,
                is_consolidated INTEGER,
                source TEXT NOT NULL,
                source_url TEXT NOT NULL,
                source_record_id TEXT,
                raw_payload_id INTEGER REFERENCES raw_payloads(id),
                retrieved_at TEXT NOT NULL,
                known_at TEXT NOT NULL,
                UNIQUE(
                    company_key, concept, unit, period_start, period_end,
                    fiscal_period, is_consolidated, source, source_record_id
                )
            );

            CREATE INDEX IF NOT EXISTS idx_financial_fact_lookup
                ON financial_facts(company_key, concept, period_end DESC);

            CREATE TABLE IF NOT EXISTS macro_observations (
                id INTEGER PRIMARY KEY,
                series_id TEXT NOT NULL,
                observed_on TEXT NOT NULL,
                value TEXT NOT NULL,
                unit TEXT NOT NULL,
                frequency TEXT NOT NULL,
                source_url TEXT NOT NULL,
                source_record_id TEXT,
                raw_payload_id INTEGER NOT NULL REFERENCES raw_payloads(id),
                retrieved_at TEXT NOT NULL,
                known_at TEXT NOT NULL,
                UNIQUE(series_id, observed_on, known_at, raw_payload_id)
            );

            CREATE INDEX IF NOT EXISTS idx_macro_observation_lookup
                ON macro_observations(series_id, observed_on DESC, known_at DESC);

            CREATE TABLE IF NOT EXISTS market_quotes (
                id INTEGER PRIMARY KEY,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                price TEXT NOT NULL,
                currency TEXT NOT NULL,
                change_value TEXT,
                change_percent TEXT,
                volume TEXT,
                source_url TEXT NOT NULL,
                raw_payload_id INTEGER NOT NULL REFERENCES raw_payloads(id),
                retrieved_at TEXT NOT NULL,
                known_at TEXT NOT NULL,
                UNIQUE(raw_payload_id, symbol, market)
            );

            CREATE INDEX IF NOT EXISTS idx_market_quote_lookup
                ON market_quotes(symbol, market, observed_at DESC);

            CREATE TABLE IF NOT EXISTS normalization_issues (
                id INTEGER PRIMARY KEY,
                raw_payload_id INTEGER NOT NULL REFERENCES raw_payloads(id),
                source TEXT NOT NULL,
                record_key TEXT,
                code TEXT NOT NULL,
                detail TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(raw_payload_id, source, record_key, code, detail)
            );
            """
        )
        self._ensure_column("financial_facts", "source_concept", "TEXT")
        self._ensure_column("financial_facts", "statement", "TEXT")
        self._ensure_column("financial_facts", "raw_payload_id", "INTEGER")
        self._deduplicate_financial_facts()
        self.connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_financial_fact_identity
            ON financial_facts (
                company_key, concept, unit,
                COALESCE(period_start, ''), period_end,
                COALESCE(fiscal_period, ''), COALESCE(is_consolidated, -1),
                source, COALESCE(source_record_id, '')
            )
            """
        )
        self.connection.commit()

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        columns = {
            str(row["name"])
            for row in self.connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in columns:
            self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _deduplicate_financial_facts(self) -> None:
        """Keep the earliest row for identical facts created before the v2 unique index."""

        self.connection.execute(
            """
            DELETE FROM financial_facts
            WHERE id NOT IN (
                SELECT MIN(id)
                FROM financial_facts
                GROUP BY
                    company_key, concept, unit,
                    COALESCE(period_start, ''), period_end,
                    COALESCE(fiscal_period, ''), COALESCE(is_consolidated, -1),
                    source, COALESCE(source_record_id, '')
            )
            """
        )

    def start_collection_run(
        self,
        request: dict[str, Any],
        *,
        started_at: datetime | None = None,
    ) -> int:
        """Create an auditable run without storing credentials."""

        started_at = started_at or datetime.now(UTC)
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO collection_runs (started_at, status, request_json)
                VALUES (?, 'running', ?)
                """,
                (started_at.isoformat(), self._canonical_json(request)),
            )
        return int(cursor.lastrowid)

    def finish_collection_run(
        self,
        run_id: int,
        *,
        status: str,
        finished_at: datetime | None = None,
    ) -> None:
        if status not in {"succeeded", "partial", "failed"}:
            raise ValueError("invalid collection run status")
        finished_at = finished_at or datetime.now(UTC)
        with self.connection:
            cursor = self.connection.execute(
                """
                UPDATE collection_runs
                SET finished_at = ?, status = ?
                WHERE id = ? AND status = 'running'
                """,
                (finished_at.isoformat(), status, run_id),
            )
        if cursor.rowcount != 1:
            raise RuntimeError("Collection run was not found or already finished")

    def save_collection_item(
        self,
        *,
        run_id: int,
        source: str,
        dataset: str,
        entity_key: str,
        status: str,
        raw_payload_id: int | None = None,
        error_type: str | None = None,
    ) -> int:
        if status not in {"succeeded", "failed"}:
            raise ValueError("invalid collection item status")
        if (status == "succeeded") != (raw_payload_id is not None):
            raise ValueError("successful collection items require a raw payload")
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO collection_items (
                    run_id, source, dataset, entity_key, status,
                    raw_payload_id, error_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    source,
                    dataset,
                    entity_key,
                    status,
                    raw_payload_id,
                    error_type,
                ),
            )
        return int(cursor.lastrowid)

    @staticmethod
    def _canonical_json(payload: dict[str, Any]) -> str:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def save_raw_payload(
        self,
        *,
        source: str,
        endpoint: str,
        entity_key: str,
        payload: dict[str, Any],
        source_url: str,
        known_at: datetime,
        retrieved_at: datetime | None = None,
    ) -> int:
        """Insert an immutable payload and return its id, reusing exact duplicates."""

        retrieved_at = retrieved_at or datetime.now(UTC)
        payload_json = self._canonical_json(payload)
        content_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        values = (
            source,
            endpoint,
            entity_key,
            retrieved_at.isoformat(),
            known_at.isoformat(),
            source_url,
            content_hash,
            payload_json,
        )
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT OR IGNORE INTO raw_payloads (
                    source, endpoint, entity_key, retrieved_at, known_at,
                    source_url, content_hash, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            if cursor.lastrowid:
                return int(cursor.lastrowid)
            row = self.connection.execute(
                """
                SELECT id FROM raw_payloads
                WHERE source = ? AND endpoint = ? AND entity_key = ? AND content_hash = ?
                """,
                (source, endpoint, entity_key, content_hash),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to save or find raw payload")
        return int(row["id"])

    def latest_raw_payload(
        self,
        *,
        source: str,
        endpoint: str,
        entity_key: str,
    ) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT payload_json FROM raw_payloads
            WHERE source = ? AND endpoint = ? AND entity_key = ?
            ORDER BY retrieved_at DESC, id DESC
            LIMIT 1
            """,
            (source, endpoint, entity_key),
        ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def latest_raw_record(
        self,
        *,
        source: str,
        endpoint: str,
        entity_key: str,
    ) -> RawPayloadRecord | None:
        row = self.connection.execute(
            """
            SELECT id, source, endpoint, entity_key, retrieved_at, known_at,
                   source_url, payload_json
            FROM raw_payloads
            WHERE source = ? AND endpoint = ? AND entity_key = ?
            ORDER BY retrieved_at DESC, id DESC
            LIMIT 1
            """,
            (source, endpoint, entity_key),
        ).fetchone()
        if row is None:
            return None
        return RawPayloadRecord(
            id=int(row["id"]),
            source=str(row["source"]),
            endpoint=str(row["endpoint"]),
            entity_key=str(row["entity_key"]),
            retrieved_at=datetime.fromisoformat(row["retrieved_at"]),
            known_at=datetime.fromisoformat(row["known_at"]),
            source_url=str(row["source_url"]),
            payload=json.loads(row["payload_json"]),
        )

    @staticmethod
    def _company_key(fact: FinancialFact) -> str:
        if fact.company.cik:
            return f"cik:{fact.company.cik}"
        if fact.company.dart_corp_code:
            return f"dart:{fact.company.dart_corp_code}"
        raise ValueError("Financial fact company has no regulatory identifier")

    def save_financial_fact(self, fact: FinancialFact) -> int:
        """Store a normalized Decimal value without floating-point conversion."""

        values = self._financial_fact_values(fact)
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT OR IGNORE INTO financial_facts (
                    company_key, concept, source_concept, statement,
                    value, unit, period_start, period_end,
                    fiscal_year, fiscal_period, is_consolidated, source,
                    source_url, source_record_id, raw_payload_id, retrieved_at, known_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            if cursor.lastrowid:
                return int(cursor.lastrowid)
            row = self.connection.execute(
                """
                SELECT id FROM financial_facts
                WHERE company_key = ? AND concept = ? AND unit = ?
                    AND period_start IS ? AND period_end = ? AND fiscal_period IS ?
                    AND is_consolidated IS ? AND source = ? AND source_record_id IS ?
                """,
                (
                    values[0],
                    values[1],
                    values[5],
                    values[6],
                    values[7],
                    values[9],
                    values[10],
                    values[11],
                    values[13],
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to save or find financial fact")
        return int(row["id"])

    def save_financial_facts(self, facts: Sequence[FinancialFact]) -> int:
        """Insert many validated facts in one transaction for large XBRL payloads."""

        if not facts:
            return 0
        values = [self._financial_fact_values(fact) for fact in facts]
        before = self.connection.total_changes
        with self.connection:
            self.connection.executemany(
                """
                INSERT OR IGNORE INTO financial_facts (
                    company_key, concept, source_concept, statement,
                    value, unit, period_start, period_end,
                    fiscal_year, fiscal_period, is_consolidated, source,
                    source_url, source_record_id, raw_payload_id, retrieved_at, known_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
        return self.connection.total_changes - before

    def replace_financial_facts(
        self,
        *,
        raw_payload_id: int,
        source: str,
        facts: Sequence[FinancialFact],
    ) -> int:
        """Atomically rebuild derived facts for one immutable raw payload."""

        if any(
            fact.provenance.raw_payload_id != raw_payload_id
            or fact.provenance.source.value != source
            for fact in facts
        ):
            raise ValueError("replacement facts must match raw payload and source")
        values = [self._financial_fact_values(fact) for fact in facts]
        with self.connection:
            self.connection.execute(
                "DELETE FROM financial_facts WHERE raw_payload_id = ? AND source = ?",
                (raw_payload_id, source),
            )
            if values:
                self.connection.executemany(
                    """
                    INSERT OR IGNORE INTO financial_facts (
                        company_key, concept, source_concept, statement,
                        value, unit, period_start, period_end,
                        fiscal_year, fiscal_period, is_consolidated, source,
                        source_url, source_record_id, raw_payload_id, retrieved_at, known_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )
        row = self.connection.execute(
            "SELECT COUNT(*) AS count FROM financial_facts WHERE raw_payload_id = ? AND source = ?",
            (raw_payload_id, source),
        ).fetchone()
        return int(row["count"])

    def _financial_fact_values(self, fact: FinancialFact) -> tuple[Any, ...]:
        return (
            self._company_key(fact),
            fact.concept,
            fact.source_concept,
            fact.statement,
            str(Decimal(fact.value)),
            fact.unit,
            fact.period_start.isoformat() if fact.period_start else None,
            fact.period_end.isoformat(),
            fact.fiscal_year,
            fact.fiscal_period,
            int(fact.is_consolidated) if fact.is_consolidated is not None else None,
            fact.provenance.source.value,
            str(fact.provenance.source_url),
            fact.provenance.source_record_id,
            fact.provenance.raw_payload_id,
            fact.provenance.retrieved_at.isoformat(),
            fact.provenance.known_at.isoformat(),
        )

    def save_macro_observation(self, observation: MacroObservation) -> int:
        if observation.provenance.raw_payload_id is None:
            raise ValueError("Macro observation requires raw_payload_id provenance")
        values = (
            observation.series_id,
            observation.observed_on.isoformat(),
            str(Decimal(observation.value)),
            observation.unit,
            observation.frequency,
            str(observation.provenance.source_url),
            observation.provenance.source_record_id,
            observation.provenance.raw_payload_id,
            observation.provenance.retrieved_at.isoformat(),
            observation.provenance.known_at.isoformat(),
        )
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT OR IGNORE INTO macro_observations (
                    series_id, observed_on, value, unit, frequency, source_url,
                    source_record_id, raw_payload_id, retrieved_at, known_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            if cursor.lastrowid:
                return int(cursor.lastrowid)
            row = self.connection.execute(
                """
                SELECT id FROM macro_observations
                WHERE series_id = ? AND observed_on = ? AND known_at = ?
                  AND raw_payload_id = ?
                """,
                (values[0], values[1], values[9], values[7]),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to save or find macro observation")
        return int(row["id"])

    def save_market_quote(self, quote: MarketQuote) -> int:
        if quote.provenance.raw_payload_id is None:
            raise ValueError("Market quote requires raw_payload_id provenance")
        values = (
            quote.symbol,
            quote.market,
            quote.observed_at.isoformat(),
            str(Decimal(quote.price)),
            quote.currency,
            str(Decimal(quote.change)) if quote.change is not None else None,
            str(Decimal(quote.change_percent)) if quote.change_percent is not None else None,
            str(Decimal(quote.volume)) if quote.volume is not None else None,
            str(quote.provenance.source_url),
            quote.provenance.raw_payload_id,
            quote.provenance.retrieved_at.isoformat(),
            quote.provenance.known_at.isoformat(),
        )
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT OR IGNORE INTO market_quotes (
                    symbol, market, observed_at, price, currency, change_value,
                    change_percent, volume, source_url, raw_payload_id,
                    retrieved_at, known_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            if cursor.lastrowid:
                return int(cursor.lastrowid)
            row = self.connection.execute(
                """
                SELECT id FROM market_quotes
                WHERE raw_payload_id = ? AND symbol = ? AND market = ?
                """,
                (values[9], values[0], values[1]),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to save or find market quote")
        return int(row["id"])

    def save_normalization_issue(
        self,
        *,
        raw_payload_id: int,
        source: str,
        code: str,
        detail: str,
        record_key: str | None = None,
    ) -> int:
        created_at = datetime.now(UTC).isoformat()
        values = (raw_payload_id, source, record_key, code, detail, created_at)
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT OR IGNORE INTO normalization_issues (
                    raw_payload_id, source, record_key, code, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            if cursor.lastrowid:
                return int(cursor.lastrowid)
            row = self.connection.execute(
                """
                SELECT id FROM normalization_issues
                WHERE raw_payload_id = ? AND source = ? AND record_key IS ?
                  AND code = ? AND detail = ?
                """,
                values[:5],
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to save or find normalization issue")
        return int(row["id"])
