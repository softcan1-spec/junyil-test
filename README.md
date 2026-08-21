# Investment Agents

SEC, OpenDART, FRED, 시장 데이터를 근거 추적 가능한 형태로 수집하고 재무제표,
KPI, 가치평가, 위험, 포트폴리오 분석을 거쳐 투자보고서를 만드는 프로젝트입니다.

## 설계 원칙

- 모든 숫자는 출처 URL, 기준 기간, 시스템이 알게 된 시점을 보존합니다.
- 계산은 결정론적 Python 코드가 담당하고 LLM은 분류, 해석, 설명에 사용합니다.
- 에이전트는 자유 형식 문장이 아니라 검증된 Pydantic 모델을 주고받습니다.
- 원본 데이터는 수정하지 않고 별도 보존하며 정규화 데이터와 분리합니다.
- 데이터가 없거나 검증에 실패하면 추정값으로 조용히 대체하지 않습니다.

SQLite 저장 계층은 원본 API 응답을 SHA-256 체크섬으로 중복 제거하고, 정규화된
재무 수치는 부동소수점 변환 없이 문자열 Decimal로 보존합니다.

## 파이프라인

```text
Sources -> Collector -> Normalization/Validation -> Financial Statements
        -> KPI / Valuation / Risk -> Portfolio -> Investment Report
```

중앙 오케스트레이터가 실행 순서, 재시도, 체크포인트와 사람 승인을 관리합니다.

## 로컬 설정

1. Python 3.11 이상을 준비합니다.
2. `.env.example`을 `.env`로 복사하고 필요한 API 키를 입력합니다.
3. 개발 의존성을 설치합니다: `python -m pip install -e ".[dev]"`
4. 테스트를 실행합니다: `python -m pytest`

실제 API 키와 `data/` 아래 수집 파일은 Git에 커밋하지 않습니다.

## 현재 단계

API 연결, 감사 가능한 원본 수집, 데이터 표준화·검증 계층이 구현되어 있습니다.
OpenDART 공식 XBRL taxonomy, SEC 공식 Financial Statement Data Sets 대조,
ALFRED 시점 데이터 수집도 지원합니다.
`.env`에 키를 입력한 뒤 다음 명령으로 개별 연결을 확인할 수 있습니다.

```text
python -m investment_agents.cli check-dart
python -m investment_agents.cli check-fred
python -m investment_agents.cli check-sec
python -m investment_agents.cli check-nhplug --symbol 005930
```

NHPLUG 커넥터는 공식 SDK를 사용해 국내 주식 현재가와 기간별 일봉을 조회합니다.
주문 API는 노출하지 않으며 `NHPLUG_ENABLE_TRADING=false`일 때만 연결 확인을 실행합니다.

## Data Collector Agent

수집 에이전트는 각 API 호출을 독립 작업으로 실행합니다. 성공한 원본 응답은 SQLite에
체크섬과 출처 URL을 함께 저장하고, 한 소스가 실패해도 나머지 결과는 보존합니다.
실행별 성공·부분 성공·실패 상태와 항목별 오류 유형도 기록하되 API 응답 오류문이나
인증정보는 저장하지 않습니다.

삼성전자 기본값으로 DART 기업·공시·재무제표, FRED 기준금리, NHPLUG 현재가를
통합 수집하려면 다음 명령을 실행합니다.

```text
python -m investment_agents.cli collect-korea
```

미국 기업은 SEC 제출자료와 XBRL 원본을 수집할 수 있습니다.

```text
python -m investment_agents.cli collect-sec --cik 0000320193
```

## Normalization / Validation

표준화 에이전트는 DART·SEC 재무수치를 공통 계정명, Decimal 값, 회계기간, 통화,
공개시점으로 변환합니다. FRED 관측값과 NHPLUG 현재가도 각각 표준 거시지표와
시장가격 모델로 저장합니다. 모든 파생 레코드는 원본 payload ID로 역추적할 수 있고,
결측값이나 잘못된 숫자·날짜는 조용히 제외하지 않고 검증 이슈로 기록합니다.

저장된 삼성전자·FRED·NHPLUG 원본을 표준화하려면 다음 명령을 실행합니다.

```text
python -m investment_agents.cli normalize
```

저장된 SEC XBRL도 함께 표준화하려면 CIK를 지정합니다.

```text
python -m investment_agents.cli normalize --sec-cik 0000320193
```

## 국내 과거 데이터

DART가 제공하는 2015년 이후 자료에서 연도별 1분기(`Q1`), 반기 누적(`H1`),
3분기 누적(`Q3YTD`), 사업연도(`FY`) 재무제표를 구분해 수집합니다. 같은 보고서의
배당, 발행·자기·유통주식수, 증자·감자 현황 원본도 함께 보존합니다. 기본값은 최근
5개 사업연도이며 `--start-year`로 최대 2015년까지 넓힐 수 있습니다.

NHPLUG 공식 기간별 시세에서는 일별 OHLCV, 기준가, 거래대금과 권리락·배당락 및
액면/주식 분할·병합 코드를 저장합니다. 공식 응답에는 수정종가 필드가 없으므로
`adjusted_close`는 비워 두며, 이후 검증된 기업행동 조정 계층에서 계산해야 합니다.

```text
python -m investment_agents.cli collect-history --start-year 2021 --end-year 2025 --market-end-date 20260821
python -m investment_agents.cli normalize-history --start-year 2021 --end-year 2025 --market-end-date 20260821
```

동일 원본을 다시 실행해도 파생 재무 레코드는 원자적으로 재구축되어 중복되지 않습니다.
다음 단계는 표준 재무수치를 재무상태표·손익계산서·현금흐름표로 조립하고 핵심 비율을
계산하는 Financial Statement Agent입니다.

## OpenDART XBRL 표준계정

국내 기업을 수집할 때 연결 재무제표용 BS·IS·CIS·CF·SCE taxonomy 양식도 함께
저장합니다. 정규화된 재무수치는 원본 계정명과 함께 다음 매핑 상태를 보존합니다.

- `canonical`: 내부 공통 계정으로 명시적으로 매핑됨
- `official-taxonomy`: OpenDART 공식 taxonomy에서 확인됨
- `standard-unverified`: 표준 형식이지만 현재 공식 양식에서 확인되지 않음
- `custom`: 표준계정코드 미사용 기업 계정
- `unmapped`: 아직 분류되지 않은 계정

표준계정코드 미사용 행은 계정명을 고유 식별자에 포함하여 서로 다른 기업 계정이 하나로
합쳐지지 않도록 처리합니다.

## SEC 공식 데이터 대조

SEC Company Facts 정규화 결과를 분기별 `SUB`, `NUM`, `TAG`, `PRE` 공식 데이터와
대조할 수 있습니다. 분기 ZIP 전체를 데이터베이스에 넣지 않고 지정한 CIK의 행만 원본으로
보존합니다.

```text
python -m investment_agents.cli collect-sec-dataset --cik 0000320193 --year 2026 --quarter 1
python -m investment_agents.cli validate-sec-dataset --cik 0000320193 --year 2026 --quarter 1
```

Company Facts는 공식 분기 데이터셋보다 범위가 넓을 수 있으므로 대조 결과는 완전 일치
여부가 아니라 동일 공시번호·태그·기간·단위·값의 교집합과 양쪽 전용 항목을 함께 표시합니다.
SEC NUM의 4자리 소수 정밀도와 주당 금액 단위 표기는 대조 전용 규칙으로만 맞추며 원본값은
변경하지 않습니다.

## ALFRED 시점 데이터

일반 FRED 수집은 시리즈의 전체 최신 이력을 저장합니다. 과거 분석에서는 특정 날짜에
실제로 알려졌던 값을 별도 ALFRED 스냅샷으로 수집하고 `vintage_date`, 실시간 유효 종료일,
공개시점을 보존합니다.

```text
python -m investment_agents.cli collect-alfred --series-id FEDFUNDS --vintage-date 2020-01-01 --observation-start 2019-01-01 --observation-end 2019-12-31
python -m investment_agents.cli normalize-alfred --series-id FEDFUNDS --vintage-date 2020-01-01
```
