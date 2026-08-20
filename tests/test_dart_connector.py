import json

import httpx
import pytest

from investment_agents.connectors import DartApiError, DartClient


def test_get_company_calls_official_endpoint_without_exposing_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/company.json"
        assert request.url.params["crtfc_key"] == "x" * 40
        assert request.url.params["corp_code"] == "00126380"
        return httpx.Response(
            200,
            json={"status": "000", "message": "정상", "corp_name": "삼성전자"},
        )

    with DartClient("x" * 40, transport=httpx.MockTransport(handler)) as client:
        payload = client.get_company("00126380")

    assert payload["corp_name"] == "삼성전자"


def test_no_filing_data_returns_empty_list() -> None:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"status": "013", "message": "조회된 데이터가 없습니다"})
    )

    with DartClient("x" * 40, transport=transport) as client:
        filings = client.list_filings(
            corp_code="00126380",
            begin_date="20260101",
            end_date="20260102",
        )

    assert filings == []


def test_api_error_does_not_include_secret_key() -> None:
    secret = "s" * 40
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            content=json.dumps({"status": "010", "message": "등록되지 않은 키"}).encode(),
        )
    )

    with (
        DartClient(secret, transport=transport) as client,
        pytest.raises(DartApiError) as error,
    ):
        client.get_company("00126380")

    assert secret not in str(error.value)
