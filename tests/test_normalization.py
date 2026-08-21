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
    assert fact["source_label"] == "자산총계"
    assert fact["mapping_status"] == "canonical"
    assert fact["statement"] == "balance-sheet"
    assert fact["value"] == "566942110000000"
    assert fact["period_start"] is None
    assert fact["period_end"] == "2025-12-31"
    assert fact["known_at"].startswith("2026-03-10")
    assert fact["raw_payload_id"] == raw_id


def test_dart_normalization_uses_taxonomy_and_separates_custom_accounts(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        save_raw(
            store,
            source="dart",
            endpoint="company",
            entity_key="00126380",
            payload={"corp_name": "삼성전자", "stock_code": "005930", "acc_mt": "12"},
            source_url="https://opendart.fss.or.kr/api/company.json",
        )
        save_raw(
            store,
            source="dart",
            endpoint="xbrl-taxonomy-BS1",
            entity_key="BS1",
            payload={
                "list": [
                    {
                        "account_id": "ifrs_Inventories",
                        "label_kor": "재고자산",
                        "sj_div": "BS1",
                    }
                ]
            },
            source_url="https://opendart.fss.or.kr/api/xbrlTaxonomy.json",
        )
        save_raw(
            store,
            source="dart",
            endpoint="financial-statements-2025",
            entity_key="00126380",
            payload={
                "list": [
                    {
                        "account_id": "ifrs-full_Inventories",
                        "account_nm": "재고자산",
                        "currency": "KRW",
                        "thstrm_amount": "10",
                        "rcept_no": "20260310002820",
                        "sj_div": "BS",
                    },
                    {
                        "account_id": "-표준계정코드 미사용-",
                        "account_nm": "계약관련자산",
                        "currency": "KRW",
                        "thstrm_amount": "20",
                        "rcept_no": "20260310002820",
                        "sj_div": "BS",
                    },
                ]
            },
            source_url="https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json",
        )

        result = NormalizationAgent(store).normalize_dart(
            corp_code="00126380", business_year=2025
        )
        rows = store.connection.execute(
            "SELECT concept, source_concept, source_label, mapping_status "
            "FROM financial_facts ORDER BY value"
        ).fetchall()

    assert result.records_written == 2
    assert tuple(rows[0]) == (
        "Inventory",
        "ifrs-full_Inventories",
        "재고자산",
        "canonical",
    )
    assert tuple(rows[1]) == (
        "custom:계약관련자산",
        "custom:계약관련자산",
        "계약관련자산",
        "custom",
    )


def test_dart_interim_normalization_uses_ytd_period(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        save_raw(
            store,
            source="dart",
            endpoint="company",
            entity_key="00126380",
            payload={"corp_name": "삼성전자", "stock_code": "005930", "acc_mt": "12"},
            source_url="https://opendart.fss.or.kr/api/company.json",
        )
        save_raw(
            store,
            source="dart",
            endpoint="financial-statements-2025-11014",
            entity_key="00126380",
            payload={
                "list": [
                    {
                        "account_id": "dart_OperatingIncomeLoss",
                        "account_nm": "영업이익",
                        "currency": "KRW",
                        "thstrm_amount": "100",
                        "rcept_no": "20251114000001",
                        "reprt_code": "11014",
                        "sj_div": "IS",
                    }
                ]
            },
            source_url="https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json",
        )

        result = NormalizationAgent(store).normalize_dart(
            corp_code="00126380", business_year=2025, report_code="11014"
        )
        row = store.connection.execute("SELECT * FROM financial_facts").fetchone()

    assert result.records_written == 1
    assert row["concept"] == "OperatingIncome"
    assert row["fiscal_period"] == "Q3YTD"
    assert row["period_start"] == "2025-01-01"
    assert row["period_end"] == "2025-09-30"


def test_dart_new_payload_replaces_same_fact_provenance(tmp_path) -> None:
    row = {
        "account_id": "ifrs-full_Assets",
        "account_nm": "자산총계",
        "currency": "KRW",
        "thstrm_amount": "100",
        "rcept_no": "20260310000001",
        "reprt_code": "11011",
        "sj_div": "BS",
    }
    with SqliteStore(tmp_path / "normalization.db") as store:
        save_raw(
            store,
            source="dart",
            endpoint="company",
            entity_key="00126380",
            payload={"corp_name": "삼성전자", "stock_code": "005930", "acc_mt": "12"},
            source_url="https://opendart.fss.or.kr/api/company.json",
        )
        save_raw(
            store,
            source="dart",
            endpoint="financial-statements-2025",
            entity_key="00126380",
            payload={"list": [row]},
            source_url="https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json",
        )
        agent = NormalizationAgent(store)
        agent.normalize_dart(corp_code="00126380", business_year=2025)
        new_raw_id = save_raw(
            store,
            source="dart",
            endpoint="financial-statements-2025-11011",
            entity_key="00126380",
            payload={"report_code": "11011", "list": [row]},
            source_url="https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json",
        )

        result = agent.normalize_dart(corp_code="00126380", business_year=2025)
        facts = store.connection.execute(
            "SELECT raw_payload_id FROM financial_facts"
        ).fetchall()

    assert result.records_written == 1
    assert [fact["raw_payload_id"] for fact in facts] == [new_raw_id]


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


def test_alfred_normalization_preserves_requested_vintage(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        save_raw(
            store,
            source="fred",
            endpoint="series",
            entity_key="GDP",
            payload={"units": "Billions of Dollars", "frequency": "Quarterly"},
            source_url="https://api.stlouisfed.org/fred/series",
        )
        save_raw(
            store,
            source="fred",
            endpoint="alfred-observations-2020-01-01",
            entity_key="GDP",
            payload={
                "mode": "alfred-point-in-time",
                "vintage_date": "2020-01-01",
                "observations": [
                    {
                        "date": "2019-10-01",
                        "realtime_start": "2020-01-01",
                        "realtime_end": "2020-01-01",
                        "value": "21751.238",
                    }
                ],
            },
            source_url="https://api.stlouisfed.org/fred/series/observations",
        )

        result = NormalizationAgent(store).normalize_fred(
            series_id="GDP",
            observations_dataset="alfred-observations-2020-01-01",
        )
        row = store.connection.execute("SELECT * FROM macro_observations").fetchone()

    assert result.records_written == 1
    assert row is not None
    assert row["vintage_date"] == "2020-01-01"
    assert row["realtime_end"] == "2020-01-01"
    assert row["known_at"].startswith("2020-01-01")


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


def test_market_history_normalization_preserves_action_indicators(tmp_path) -> None:
    with SqliteStore(tmp_path / "normalization.db") as store:
        raw_id = save_raw(
            store,
            source="market",
            endpoint="period-prices-20260821",
            entity_key="KRX:005930",
            payload={
                "Output_1": [
                    {
                        "bsop_date": "20260820",
                        "stck_oprc": "70000",
                        "stck_hgpr": "71000",
                        "stck_lwpr": "69500",
                        "stck_prpr": "70500",
                        "vol": "123456",
                        "tr_pbmn": "8700000000",
                        "stck_sdpr": "69000",
                        "flng_cls_code": "02",
                        "fcam_mod_cls_code": "00",
                        "vol_prtt_rate": "1.00",
                    }
                ]
            },
            source_url="https://api.nhplug.com:8443/krstock/quote/v1/period",
        )

        result = NormalizationAgent(store).normalize_market_history(
            symbol="005930", end_date="20260821"
        )
        row = store.connection.execute("SELECT * FROM market_bars").fetchone()

    assert result.records_written == 1
    assert row["raw_payload_id"] == raw_id
    assert row["trading_date"] == "2026-08-20"
    assert row["close_value"] == "70500"
    assert row["adjusted_close"] is None
    assert row["ex_rights_code"] == "02"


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
