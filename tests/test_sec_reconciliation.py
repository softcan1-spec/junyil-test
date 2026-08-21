from datetime import UTC, datetime

from investment_agents.agents import NormalizationAgent, SecDatasetReconciliationAgent
from investment_agents.storage import SqliteStore

NOW = datetime(2026, 8, 21, tzinfo=UTC)


def _save_raw(
    store: SqliteStore,
    *,
    endpoint: str,
    payload: dict[str, object],
) -> None:
    store.save_raw_payload(
        source="sec",
        endpoint=endpoint,
        entity_key="0000320193",
        payload=payload,
        source_url="https://www.sec.gov/files/dera/data/financial-statement-data-sets/2026q1.zip",
        known_at=NOW,
        retrieved_at=NOW,
    )


def test_sec_reconciliation_matches_company_facts_to_official_num_rows(tmp_path) -> None:
    with SqliteStore(tmp_path / "reconcile.db") as store:
        _save_raw(
            store,
            endpoint="company-facts",
            payload={
                "entityName": "Apple Inc.",
                "facts": {
                    "us-gaap": {
                        "Revenues": {
                            "label": "Revenue",
                            "units": {
                                "USD": [
                                    {
                                        "accn": "0000320193-26-000001",
                                        "start": "2025-10-01",
                                        "end": "2025-12-31",
                                        "filed": "2026-01-30",
                                        "form": "10-Q",
                                        "fp": "Q1",
                                        "fy": 2026,
                                        "val": 100,
                                    }
                                ],
                                "USD/shares": [
                                    {
                                        "accn": "0000320193-26-000001",
                                        "start": "2025-10-01",
                                        "end": "2025-12-31",
                                        "filed": "2026-01-30",
                                        "form": "10-Q",
                                        "fp": "Q1",
                                        "fy": 2026,
                                        "val": 0.00001,
                                    }
                                ]
                            },
                        }
                    }
                },
            },
        )
        NormalizationAgent(store).normalize_sec(cik="320193")
        _save_raw(
            store,
            endpoint="financial-statement-dataset-2026q1",
            payload={
                "sub": [{"adsh": "0000320193-26-000001", "cik": "320193"}],
                "num": [
                    {
                        "adsh": "0000320193-26-000001",
                        "tag": "Revenues",
                        "ddate": "20251231",
                        "uom": "USD",
                        "segments": "",
                        "coreg": "",
                        "value": "100.0000",
                    },
                    {
                        "adsh": "0000320193-26-000001",
                        "tag": "Revenues",
                        "ddate": "20251231",
                        "uom": "USD/shares",
                        "segments": "",
                        "coreg": "",
                        "value": "0.0000",
                    }
                ],
            },
        )

        result = SecDatasetReconciliationAgent(store).reconcile(
            cik="320193", year=2026, quarter=1
        )

    assert result.normalized_facts == 2
    assert result.official_facts == 2
    assert result.matched_facts == 2
    assert result.coverage == 1.0
