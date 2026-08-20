"""SQLite persistence for immutable source payloads and normalized facts."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from investment_agents.domain import FinancialFact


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
                retrieved_at TEXT NOT NULL,
                known_at TEXT NOT NULL,
                UNIQUE(
                    company_key, concept, unit, period_start, period_end,
                    fiscal_period, is_consolidated, source, source_record_id
                )
            );

            CREATE INDEX IF NOT EXISTS idx_financial_fact_lookup
                ON financial_facts(company_key, concept, period_end DESC);
            """
        )
        self.connection.commit()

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

    @staticmethod
    def _company_key(fact: FinancialFact) -> str:
        if fact.company.cik:
            return f"cik:{fact.company.cik}"
        if fact.company.dart_corp_code:
            return f"dart:{fact.company.dart_corp_code}"
        raise ValueError("Financial fact company has no regulatory identifier")

    def save_financial_fact(self, fact: FinancialFact) -> int:
        """Store a normalized Decimal value without floating-point conversion."""

        values = (
            self._company_key(fact),
            fact.concept,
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
            fact.provenance.retrieved_at.isoformat(),
            fact.provenance.known_at.isoformat(),
        )
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT OR IGNORE INTO financial_facts (
                    company_key, concept, value, unit, period_start, period_end,
                    fiscal_year, fiscal_period, is_consolidated, source,
                    source_url, source_record_id, retrieved_at, known_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    values[3],
                    values[4],
                    values[5],
                    values[7],
                    values[8],
                    values[9],
                    values[11],
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to save or find financial fact")
        return int(row["id"])
