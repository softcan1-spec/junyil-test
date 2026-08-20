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

1단계 프로젝트 기반과 공통 데이터 계약이 구현되어 있습니다. OpenDART 커넥터는
기업개황, 공시목록, 전체 재무제표 조회를 지원합니다. `.env`에 새 키를 입력한 뒤
다음 명령으로 연결을 확인할 수 있습니다.

```text
python -m investment_agents.cli check-dart
python -m investment_agents.cli check-fred
python -m investment_agents.cli check-sec
python -m investment_agents.cli check-nhplug --symbol 005930
```

NHPLUG 커넥터는 공식 SDK를 사용한 국내 주식 현재가 조회 전용입니다. 주문 API는
노출하지 않으며 `NHPLUG_ENABLE_TRADING=false`일 때만 연결 확인을 실행합니다.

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

다음 단계에서는 저장된 원본의 스키마·단위·기간을 검증하고 표준 데이터로 변환합니다.
