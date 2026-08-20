from datetime import UTC, datetime

from investment_agents.agents import NormalizationAgent
from investment_agents.storage import SqliteStore

NOW = datetime(2026, 8, 20, tzinfo=UTC)


def save_raw(
    store: SqliteStore,
    *,
    source: str,
    endpoint: str,
    entity_key: str,
    payload: dict[str, object],
    source_url: str,
) -> int:
    return store.save_raw_payload(
        source=source,
        endpoint=endpoint,
        entity_key=entity_key,
        payload=payload,
        source_url=source_url,
        known_at=NOW,
        retrieved_at=NOW,
    )


def test_dart_normalization_maps_concept_period_and_filing_date(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        save_raw(
            store,
            source="dart",
            endpoint="company",
            entity_key="00126380",
            payload={
                "corp_name": "삼성전자",
                "stock_code": "005930",
                "acc_mt": "12",
            },
            source_url="https://opendart.fss.or.kr/api/company.json",
        )
        raw_id = save_raw(
            store,
            source="dart",
            endpoint="financial-statements-2025",
            entity_key="00126380",
            payload={
                "list": [
                    {
                        "account_id": "ifrs-full_Assets",
                        "account_nm": "자산총계",
                        "currency": "KRW",
                        "thstrm_amount": "566,942,110,000,000",
                        "rcept_no": "20260310002820",
                        "reprt_code": "11011",
                        "sj_div": "BS",
                        "ord": "1",
                    }
                ]
            },
            source_url="https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json",
        )

        result = NormalizationAgent(store).normalize_dart(corp_code="00126380", business_year=2025)
        NormalizationAgent(store).normalize_dart(corp_code="00126380", business_year=2025)
        fact = store.connection.execute("SELECT * FROM financial_facts").fetchone()
        fact_count = store.connection.execute("SELECT COUNT(*) FROM financial_facts").fetchone()[0]

    assert result.records_written == 1
    assert fact_count == 1
    assert result.issues == 0
    assert fact is not None
    assert fact["concept"] == "Assets"
    assert fact["source_concept"] == "ifrs-full_Assets"
    assert fact["statement"] == "balance-sheet"
    assert fact["value"] == "566942110000000"
    assert fact["period_start"] is None
    assert fact["period_end"] == "2025-12-31"
    assert fact["known_at"].startswith("2026-03-10")
    assert fact["raw_payload_id"] == raw_id


def test_fred_normalization_records_missing_value_as_issue(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        save_raw(
            store,
            source="fred",
            endpoint="series",
            entity_key="FEDFUNDS",
            payload={"units": "Percent", "frequency": "Monthly"},
            source_url="https://api.stlouisfed.org/fred/series",
        )
        raw_id = save_raw(
            store,
            source="fred",
            endpoint="observations",
            entity_key="FEDFUNDS",
            payload={
                "observations": [
                    {"date": "2026-06-01", "realtime_start": "2026-07-01", "value": "4.1"},
                    {"date": "2026-07-01", "realtime_start": "2026-08-01", "value": "."},
                ]
            },
            source_url="https://api.stlouisfed.org/fred/series/observations",
        )

        result = NormalizationAgent(store).normalize_fred(series_id="FEDFUNDS")
        observation = store.connection.execute("SELECT * FROM macro_observations").fetchone()
        issue = store.connection.execute("SELECT * FROM normalization_issues").fetchone()

    assert result.records_written == 1
    assert result.issues == 1
    assert observation is not None
    assert observation["value"] == "4.1"
    assert observation["known_at"].startswith("2026-07-01")
    assert observation["raw_payload_id"] == raw_id
    assert issue is not None
    assert issue["code"] == "invalid-macro-observation"


def test_market_normalization_preserves_decimal_values(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        raw_id = save_raw(
            store,
            source="market",
            endpoint="current-price",
            entity_key="KRX:005930",
            payload={
                "Output_0": {
                    "stck_prpr": 271000,
                    "prdy_vrss": 23500,
                    "prdy_ctrt": 9.49,
                    "acml_vol": 26093355,
                }
            },
            source_url="https://api.nhplug.com:8443/krstock/quote/v1/currentPrice",
        )

        result = NormalizationAgent(store).normalize_market(symbol="005930")
        quote = store.connection.execute("SELECT * FROM market_quotes").fetchone()

    assert result.records_written == 1
    assert quote is not None
    assert quote["price"] == "271000"
    assert quote["change_percent"] == "9.49"
    assert quote["raw_payload_id"] == raw_id


def test_sec_normalization_maps_us_gaap_revenue(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        raw_id = save_raw(
            store,
            source="sec",
            endpoint="company-facts",
            entity_key="0000320193",
            payload={
                "entityName": "Apple Inc.",
                "facts": {
                    "us-gaap": {
                        "Revenues": {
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
                                ]
                            }
                        }
                    }
                },
            },
            source_url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
        )

        result = NormalizationAgent(store).normalize_sec(cik="320193")
        fact = store.connection.execute("SELECT * FROM financial_facts").fetchone()

    assert result.records_written == 1
    assert fact is not None
    assert fact["company_key"] == "cik:0000320193"
    assert fact["concept"] == "Revenue"
    assert fact["source_concept"] == "us-gaap_Revenues"
    assert fact["raw_payload_id"] == raw_id
