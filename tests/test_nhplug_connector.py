import pytest

from investment_agents.connectors.nhplug import NhplugApiError, NhplugMarketClient


def test_current_price_uses_official_read_only_endpoint() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def fake_call(path: str, payload: dict[str, str]) -> dict[str, object]:
        calls.append((path, payload))
        return {"rsp_cd": "00000", "Output_0": {"price": "70000"}}

    client = NhplugMarketClient(call_api=fake_call)

    result = client.get_domestic_current_price("005930")

    assert result["Output_0"] == {"price": "70000"}
    assert calls == [
        (
            "/krstock/quote/v1/currentPrice",
            {"iem_cd": "005930", "market_cd": "KRX"},
        )
    ]


def test_trading_flag_is_rejected() -> None:
    with pytest.raises(ValueError, match="조회 전용"):
        NhplugMarketClient(trading_enabled=True)


def test_invalid_symbol_is_rejected_before_call() -> None:
    client = NhplugMarketClient(call_api=lambda *_: {})

    with pytest.raises(ValueError, match="six-digit"):
        client.get_domestic_current_price("5930")


def test_sdk_error_is_sanitized() -> None:
    def fail(*_: object) -> dict[str, object]:
        raise RuntimeError("secret-value")

    client = NhplugMarketClient(call_api=fail)

    with pytest.raises(NhplugApiError, match="현재가 조회에 실패") as caught:
        client.get_domestic_current_price("005930")

    assert "secret-value" not in str(caught.value)


def test_period_prices_use_official_read_only_endpoint() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def fake_call(path: str, payload: dict[str, str]) -> dict[str, object]:
        calls.append((path, payload))
        return {"Output_1": []}

    client = NhplugMarketClient(call_api=fake_call)
    result = client.get_domestic_period_prices(
        "005930", end_date="20260821", count=2500
    )

    assert result == {"Output_1": []}
    assert calls[0][0] == "/krstock/quote/v1/period"
    assert calls[0][1]["gubun"] == "1"
    assert calls[0][1]["array_cnt"] == "2500"


def test_period_prices_validate_end_date() -> None:
    client = NhplugMarketClient(call_api=lambda *_: {})
    with pytest.raises(ValueError, match="YYYYMMDD"):
        client.get_domestic_period_prices("005930", end_date="2026-08-21")
