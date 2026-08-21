"""Connection checks for local development."""

import argparse
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

from investment_agents.agents import (
    CollectionReport,
    DataCollectorAgent,
    NormalizationAgent,
    NormalizationReport,
    SecDatasetReconciliationAgent,
    alfred_collection_tasks,
    dart_collection_tasks,
    dart_historical_collection_tasks,
    fred_collection_tasks,
    nhplug_collection_tasks,
    nhplug_history_collection_tasks,
    sec_collection_tasks,
    sec_dataset_collection_tasks,
)
from investment_agents.config import settings
from investment_agents.connectors import (
    DartClient,
    FredClient,
    NhplugMarketClient,
    SecClient,
    SecFinancialStatementDatasetClient,
)
from investment_agents.storage import SqliteStore


def check_dart(corp_code: str) -> None:
    if not settings.dart_api_key:
        raise SystemExit("DART_API_KEY가 없습니다. 로컬 .env 파일에 새 키를 입력하세요.")

    with DartClient(settings.dart_api_key) as client:
        company = client.get_company(corp_code)
    print(f"OpenDART 연결 성공: {company.get('corp_name', corp_code)}")


def check_fred(series_id: str) -> None:
    if not settings.fred_api_key:
        raise SystemExit("FRED_API_KEY가 없습니다. 로컬 .env 파일에 키를 입력하세요.")

    with FredClient(settings.fred_api_key) as client:
        series = client.get_series(series_id)
        observations = client.get_observations(series_id, limit=1, sort_order="desc")
    latest_date = observations[0]["date"] if observations else "관측값 없음"
    print(f"FRED 연결 성공: {series.get('title', series_id)} / 최근 관측일 {latest_date}")


def check_sec(cik: str) -> None:
    with SecClient(settings.sec_user_agent) as client:
        submissions = client.get_submissions(cik)
        facts = client.get_company_facts(cik)
    fact_count = sum(
        len(concepts) for taxonomy in facts.get("facts", {}).values() for concepts in [taxonomy]
    )
    print(f"SEC 연결 성공: {submissions.get('name', cik)} / XBRL 개념 {fact_count}개")


def check_nhplug(symbol: str, market: str) -> None:
    if not settings.nhplug_app_key or not settings.nhplug_app_secret:
        raise SystemExit("NHPLUG_APP_KEY 또는 NHPLUG_APP_SECRET이 .env에 없습니다.")
    if settings.nhplug_enable_trading:
        raise SystemExit("안전을 위해 NHPLUG_ENABLE_TRADING=false로 설정해야 합니다.")

    client = NhplugMarketClient(trading_enabled=settings.nhplug_enable_trading)
    quote = client.get_domestic_current_price(symbol, market=market)
    output = quote.get("Output_0") or quote.get("output") or quote.get("data") or quote
    if isinstance(output, list):
        output = output[0] if output else {}
    price = _first_value(
        output,
        "stck_prpr",
        "now_prc",
        "current_price",
        "price",
        "close",
    )
    price_text = f" / 현재가 {price}" if price is not None else ""
    print(f"NHPLUG 연결 성공: {market} {symbol}{price_text}")


def _first_value(payload: object, *keys: str) -> object | None:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        if payload.get(key) not in (None, ""):
            return payload[key]
    return None


def _database_path() -> Path:
    prefix = "sqlite:///"
    if not settings.database_url.startswith(prefix):
        raise SystemExit("현재 Data Collector는 sqlite:/// 데이터베이스만 지원합니다.")
    return Path(settings.database_url.removeprefix(prefix))


def _print_collection_report(report: CollectionReport) -> None:
    print(
        f"수집 실행 #{report.run_id}: {report.status.value} "
        f"(성공 {report.succeeded}, 실패 {report.failed})"
    )
    for item in report.items:
        suffix = f" / {item.error_type}" if item.error_type else ""
        print(f"- {item.source.value}:{item.dataset}:{item.entity_key} {item.status.value}{suffix}")


def collect_korea(
    *,
    corp_code: str,
    symbol: str,
    business_year: int,
    begin_date: str,
    end_date: str,
    fred_series: list[str],
) -> None:
    missing = [
        name
        for name, value in (
            ("DART_API_KEY", settings.dart_api_key),
            ("FRED_API_KEY", settings.fred_api_key),
            ("NHPLUG_APP_KEY", settings.nhplug_app_key),
            ("NHPLUG_APP_SECRET", settings.nhplug_app_secret),
        )
        if not value
    ]
    if missing:
        raise SystemExit(f"필수 설정이 없습니다: {', '.join(missing)}")
    if settings.nhplug_enable_trading:
        raise SystemExit("안전을 위해 NHPLUG_ENABLE_TRADING=false로 설정해야 합니다.")

    with ExitStack() as stack:
        dart = stack.enter_context(DartClient(settings.dart_api_key))
        fred = stack.enter_context(FredClient(settings.fred_api_key))
        store = stack.enter_context(SqliteStore(_database_path()))
        market = NhplugMarketClient(trading_enabled=False)
        tasks = [
            *dart_collection_tasks(
                dart,
                corp_code=corp_code,
                business_year=business_year,
                begin_date=begin_date,
                end_date=end_date,
            ),
            *fred_collection_tasks(fred, series_ids=fred_series),
            *nhplug_collection_tasks(market, symbol=symbol),
        ]
        report = DataCollectorAgent(store).collect(
            tasks,
            request={
                "kind": "korea-company",
                "corp_code": corp_code,
                "symbol": symbol,
                "business_year": business_year,
                "begin_date": begin_date,
                "end_date": end_date,
                "fred_series": fred_series,
            },
        )
    _print_collection_report(report)


def collect_sec(cik: str) -> None:
    with SecClient(settings.sec_user_agent) as sec, SqliteStore(_database_path()) as store:
        report = DataCollectorAgent(store).collect(
            sec_collection_tasks(sec, cik=cik),
            request={"kind": "sec-company", "cik": sec.normalize_cik(cik)},
        )
    _print_collection_report(report)


def collect_sec_dataset(*, cik: str, year: int, quarter: int) -> None:
    with (
        SecFinancialStatementDatasetClient(settings.sec_user_agent) as sec_dataset,
        SqliteStore(_database_path()) as store,
    ):
        report = DataCollectorAgent(store).collect(
            sec_dataset_collection_tasks(
                sec_dataset,
                cik=cik,
                year=year,
                quarter=quarter,
            ),
            request={
                "kind": "sec-financial-statement-dataset",
                "cik": SecClient.normalize_cik(cik),
                "year": year,
                "quarter": quarter,
            },
        )
    _print_collection_report(report)


def validate_sec_dataset(*, cik: str, year: int, quarter: int) -> None:
    with SqliteStore(_database_path()) as store:
        result = SecDatasetReconciliationAgent(store).reconcile(
            cik=cik,
            year=year,
            quarter=quarter,
        )
    print(
        "SEC 공식 데이터 대조: "
        f"일치 {result.matched_facts} / 정규화 {result.normalized_facts} "
        f"(일치율 {result.coverage:.1%}) / 공식자료 {result.official_facts}"
    )
    print(
        f"- Company Facts에만 존재: {result.normalized_only} / "
        f"공식 분기 데이터셋에만 존재: {result.official_only}"
    )


def collect_alfred(
    *,
    series_ids: list[str],
    vintage_date: str,
    observation_start: str | None,
    observation_end: str | None,
) -> None:
    if not settings.fred_api_key:
        raise SystemExit("FRED_API_KEY가 없습니다. 로컬 .env 파일에 키를 입력하세요.")
    with FredClient(settings.fred_api_key) as fred, SqliteStore(_database_path()) as store:
        report = DataCollectorAgent(store).collect(
            alfred_collection_tasks(
                fred,
                series_ids=series_ids,
                vintage_date=vintage_date,
                observation_start=observation_start,
                observation_end=observation_end,
            ),
            request={
                "kind": "alfred-point-in-time",
                "series_ids": series_ids,
                "vintage_date": vintage_date,
                "observation_start": observation_start,
                "observation_end": observation_end,
            },
        )
    _print_collection_report(report)


def normalize_alfred(*, series_ids: list[str], vintage_date: str) -> None:
    dataset = f"alfred-observations-{vintage_date}"
    with SqliteStore(_database_path()) as store:
        agent = NormalizationAgent(store)
        results = [
            agent.normalize_fred(series_id=series_id, observations_dataset=dataset)
            for series_id in series_ids
        ]
        report = NormalizationReport(results=results)
    print(f"ALFRED 표준화 완료: 레코드 {report.records_written}개 / 이슈 {report.issues}개")


def normalize_data(
    *,
    corp_code: str,
    symbol: str,
    business_year: int,
    fred_series: list[str],
    sec_cik: str | None,
) -> None:
    with SqliteStore(_database_path()) as store:
        agent = NormalizationAgent(store)
        results = [
            agent.normalize_dart(corp_code=corp_code, business_year=business_year),
            *(agent.normalize_fred(series_id=series_id) for series_id in fred_series),
            agent.normalize_market(symbol=symbol),
        ]
        if sec_cik:
            results.append(agent.normalize_sec(cik=sec_cik))
        report = NormalizationReport(results=results)

    print(f"표준화 완료: 레코드 {report.records_written}개 / 검증 이슈 {report.issues}개")
    for result in report.results:
        print(
            f"- {result.source.value}: 레코드 {result.records_written}개 / 이슈 {result.issues}개"
        )


def collect_history(
    *,
    corp_code: str,
    symbol: str,
    start_year: int,
    end_year: int,
    market_end_date: str,
    market_count: int,
) -> None:
    if not settings.dart_api_key:
        raise SystemExit("DART_API_KEY가 없습니다. 로컬 .env 파일에 키를 입력하세요.")
    if not settings.nhplug_app_key or not settings.nhplug_app_secret:
        raise SystemExit("NHPLUG_APP_KEY 또는 NHPLUG_APP_SECRET이 .env에 없습니다.")
    with DartClient(settings.dart_api_key) as dart, SqliteStore(_database_path()) as store:
        market = NhplugMarketClient(trading_enabled=False)
        tasks = [
            *dart_historical_collection_tasks(
                dart,
                corp_code=corp_code,
                start_year=start_year,
                end_year=end_year,
            ),
            *nhplug_history_collection_tasks(
                market,
                symbol=symbol,
                end_date=market_end_date,
                count=market_count,
            ),
        ]
        report = DataCollectorAgent(store).collect(
            tasks,
            request={
                "kind": "korea-history",
                "corp_code": corp_code,
                "symbol": symbol,
                "start_year": start_year,
                "end_year": end_year,
                "market_end_date": market_end_date,
                "market_count": market_count,
            },
        )
    _print_collection_report(report)


def normalize_history(
    *,
    corp_code: str,
    symbol: str,
    start_year: int,
    end_year: int,
    market_end_date: str,
) -> None:
    report_codes = ("11013", "11012", "11014", "11011")
    with SqliteStore(_database_path()) as store:
        agent = NormalizationAgent(store)
        results = []
        for year in range(start_year, end_year + 1):
            for report_code in report_codes:
                try:
                    results.append(
                        agent.normalize_dart(
                            corp_code=corp_code,
                            business_year=year,
                            report_code=report_code,
                        )
                    )
                except ValueError as exc:
                    if "수집된 원본이 없습니다" not in str(exc):
                        raise
        results.append(
            agent.normalize_market_history(symbol=symbol, end_date=market_end_date)
        )
        report = NormalizationReport(results=results)
    print(
        f"과거 데이터 표준화 완료: 레코드 {report.records_written}개 / "
        f"검증 이슈 {report.issues}개"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Investment Agents connection checks")
    subparsers = parser.add_subparsers(dest="command", required=True)

    dart_parser = subparsers.add_parser("check-dart", help="OpenDART 연결 확인")
    dart_parser.add_argument("--corp-code", default="00126380", help="DART 고유번호")

    fred_parser = subparsers.add_parser("check-fred", help="FRED 연결 확인")
    fred_parser.add_argument("--series-id", default="GDP", help="FRED 시리즈 ID")

    sec_parser = subparsers.add_parser("check-sec", help="SEC EDGAR 연결 확인")
    sec_parser.add_argument("--cik", default="0000320193", help="SEC CIK")

    nhplug_parser = subparsers.add_parser("check-nhplug", help="NHPLUG 현재가 연결 확인")
    nhplug_parser.add_argument("--symbol", default="005930", help="국내 주식 종목코드")
    nhplug_parser.add_argument("--market", default="KRX", help="시장 코드")

    today = datetime.now(UTC).date()
    korea_parser = subparsers.add_parser(
        "collect-korea",
        help="DART·FRED·NHPLUG 국내 종목 데이터 통합 수집",
    )
    korea_parser.add_argument("--corp-code", default="00126380", help="DART 고유번호")
    korea_parser.add_argument("--symbol", default="005930", help="국내 주식 종목코드")
    korea_parser.add_argument(
        "--business-year",
        type=int,
        default=today.year - 1,
        help="재무제표 사업연도",
    )
    korea_parser.add_argument(
        "--begin-date",
        default=f"{today.year}0101",
        help="공시 조회 시작일 YYYYMMDD",
    )
    korea_parser.add_argument(
        "--end-date",
        default=today.strftime("%Y%m%d"),
        help="공시 조회 종료일 YYYYMMDD",
    )
    korea_parser.add_argument(
        "--fred-series",
        action="append",
        default=["FEDFUNDS"],
        help="FRED 시리즈 ID(반복 지정 가능)",
    )

    collect_sec_parser = subparsers.add_parser(
        "collect-sec",
        help="SEC 제출자료·XBRL 원본 통합 수집",
    )
    collect_sec_parser.add_argument("--cik", default="0000320193", help="SEC CIK")

    sec_dataset_parser = subparsers.add_parser(
        "collect-sec-dataset",
        help="SEC 공식 분기 Financial Statement Data Set 수집",
    )
    sec_dataset_parser.add_argument("--cik", default="0000320193", help="SEC CIK")
    sec_dataset_parser.add_argument("--year", type=int, required=True, help="달력 연도")
    sec_dataset_parser.add_argument(
        "--quarter", type=int, choices=(1, 2, 3, 4), required=True, help="달력 분기"
    )

    sec_validate_parser = subparsers.add_parser(
        "validate-sec-dataset",
        help="정규화 SEC facts를 공식 분기 데이터셋과 대조",
    )
    sec_validate_parser.add_argument("--cik", default="0000320193", help="SEC CIK")
    sec_validate_parser.add_argument("--year", type=int, required=True, help="달력 연도")
    sec_validate_parser.add_argument(
        "--quarter", type=int, choices=(1, 2, 3, 4), required=True, help="달력 분기"
    )

    alfred_parser = subparsers.add_parser(
        "collect-alfred",
        help="특정 날짜 당시 알려진 ALFRED 시계열 수집",
    )
    alfred_parser.add_argument(
        "--series-id", action="append", required=True, help="FRED 시리즈 ID(반복 가능)"
    )
    alfred_parser.add_argument(
        "--vintage-date", required=True, help="당시 정보 기준일 YYYY-MM-DD"
    )
    alfred_parser.add_argument("--observation-start", default=None, help="관측 시작일")
    alfred_parser.add_argument("--observation-end", default=None, help="관측 종료일")

    normalize_alfred_parser = subparsers.add_parser(
        "normalize-alfred",
        help="수집된 ALFRED 시점 데이터를 표준화",
    )
    normalize_alfred_parser.add_argument(
        "--series-id", action="append", required=True, help="FRED 시리즈 ID(반복 가능)"
    )
    normalize_alfred_parser.add_argument(
        "--vintage-date", required=True, help="수집한 정보 기준일 YYYY-MM-DD"
    )

    normalize_parser = subparsers.add_parser(
        "normalize",
        help="저장된 원본을 검증된 공통 데이터 모델로 변환",
    )
    normalize_parser.add_argument("--corp-code", default="00126380", help="DART 고유번호")
    normalize_parser.add_argument("--symbol", default="005930", help="국내 주식 종목코드")
    normalize_parser.add_argument(
        "--business-year",
        type=int,
        default=today.year - 1,
        help="DART 재무제표 사업연도",
    )
    normalize_parser.add_argument(
        "--fred-series",
        action="append",
        default=["FEDFUNDS"],
        help="정규화할 FRED 시리즈 ID",
    )
    normalize_parser.add_argument(
        "--sec-cik",
        default=None,
        help="SEC XBRL도 정규화할 경우 CIK 지정",
    )

    history_parser = subparsers.add_parser(
        "collect-history",
        help="DART 다기간 재무·배당·주식수와 NHPLUG 일봉 수집",
    )
    history_parser.add_argument("--corp-code", default="00126380")
    history_parser.add_argument("--symbol", default="005930")
    history_parser.add_argument("--start-year", type=int, default=today.year - 5)
    history_parser.add_argument("--end-year", type=int, default=today.year - 1)
    history_parser.add_argument("--market-end-date", default=today.strftime("%Y%m%d"))
    history_parser.add_argument("--market-count", type=int, default=2500)

    normalize_history_parser = subparsers.add_parser(
        "normalize-history",
        help="수집된 DART 다기간 재무와 NHPLUG 일봉 표준화",
    )
    normalize_history_parser.add_argument("--corp-code", default="00126380")
    normalize_history_parser.add_argument("--symbol", default="005930")
    normalize_history_parser.add_argument("--start-year", type=int, default=today.year - 5)
    normalize_history_parser.add_argument("--end-year", type=int, default=today.year - 1)
    normalize_history_parser.add_argument(
        "--market-end-date", default=today.strftime("%Y%m%d")
    )

    args = parser.parse_args()
    if args.command == "check-dart":
        check_dart(args.corp_code)
    elif args.command == "check-fred":
        check_fred(args.series_id)
    elif args.command == "check-sec":
        check_sec(args.cik)
    elif args.command == "check-nhplug":
        check_nhplug(args.symbol, args.market)
    elif args.command == "collect-korea":
        collect_korea(
            corp_code=args.corp_code,
            symbol=args.symbol,
            business_year=args.business_year,
            begin_date=args.begin_date,
            end_date=args.end_date,
            fred_series=args.fred_series,
        )
    elif args.command == "collect-sec":
        collect_sec(args.cik)
    elif args.command == "collect-sec-dataset":
        collect_sec_dataset(cik=args.cik, year=args.year, quarter=args.quarter)
    elif args.command == "validate-sec-dataset":
        validate_sec_dataset(cik=args.cik, year=args.year, quarter=args.quarter)
    elif args.command == "collect-alfred":
        collect_alfred(
            series_ids=args.series_id,
            vintage_date=args.vintage_date,
            observation_start=args.observation_start,
            observation_end=args.observation_end,
        )
    elif args.command == "normalize-alfred":
        normalize_alfred(series_ids=args.series_id, vintage_date=args.vintage_date)
    elif args.command == "normalize":
        normalize_data(
            corp_code=args.corp_code,
            symbol=args.symbol,
            business_year=args.business_year,
            fred_series=args.fred_series,
            sec_cik=args.sec_cik,
        )
    elif args.command == "collect-history":
        collect_history(
            corp_code=args.corp_code,
            symbol=args.symbol,
            start_year=args.start_year,
            end_year=args.end_year,
            market_end_date=args.market_end_date,
            market_count=args.market_count,
        )
    elif args.command == "normalize-history":
        normalize_history(
            corp_code=args.corp_code,
            symbol=args.symbol,
            start_year=args.start_year,
            end_year=args.end_year,
            market_end_date=args.market_end_date,
        )


if __name__ == "__main__":
    main()
