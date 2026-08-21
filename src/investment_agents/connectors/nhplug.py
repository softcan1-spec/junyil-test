"""Read-only NAMUH PLUG market-data adapter built on the official SDK."""

from collections.abc import Callable
from typing import Any

from nhplug import call as nhplug_call


class NhplugApiError(RuntimeError):
    """A sanitized NHPLUG error that does not expose credentials or tokens."""


class NhplugMarketClient:
    """Expose only market-data endpoints; order endpoints are intentionally absent."""

    current_price_path = "/krstock/quote/v1/currentPrice"
    period_price_path = "/krstock/quote/v1/period"

    def __init__(
        self,
        *,
        trading_enabled: bool = False,
        call_api: Callable[..., dict[str, Any]] = nhplug_call,
    ) -> None:
        if trading_enabled:
            raise ValueError("이 프로젝트의 NHPLUG 커넥터는 조회 전용입니다")
        self._call_api = call_api

    def get_domestic_current_price(
        self,
        symbol: str,
        *,
        market: str = "KRX",
    ) -> dict[str, Any]:
        """Return the current quote for a six-digit Korean stock code."""

        if len(symbol) != 6 or not symbol.isdigit():
            raise ValueError("symbol must be a six-digit Korean stock code")
        if not market or len(market) > 10:
            raise ValueError("market must be a short market code")

        try:
            return self._call_api(
                self.current_price_path,
                {"iem_cd": symbol, "market_cd": market},
            )
        except Exception as exc:
            raise NhplugApiError("NHPLUG 현재가 조회에 실패했습니다") from exc

    def get_domestic_period_prices(
        self,
        symbol: str,
        *,
        end_date: str,
        count: int = 500,
        interval: str = "1",
        market: str = "KRX",
        market_division: str = "1",
    ) -> dict[str, Any]:
        """Return official NHPLUG period bars (1=day, 2=week, 3=month, 4=year)."""

        if len(symbol) != 6 or not symbol.isdigit():
            raise ValueError("symbol must be a six-digit Korean stock code")
        if len(end_date) != 8 or not end_date.isdigit():
            raise ValueError("end_date must use YYYYMMDD")
        if not 1 <= count <= 9999:
            raise ValueError("count must be between 1 and 9999")
        if interval not in {"1", "2", "3", "4"}:
            raise ValueError("interval must be 1 (day), 2 (week), 3 (month), or 4 (year)")
        try:
            return self._call_api(
                self.period_price_path,
                {
                    "market_cd": market,
                    "iem_cd": symbol,
                    "mrkt_div_cls_code": market_division,
                    "edate": end_date,
                    "array_cnt": str(count),
                    "gubun": interval,
                    "out1_scale_change": "0",
                    "out2_scale_change": "0",
                },
            )
        except Exception as exc:
            raise NhplugApiError("NHPLUG 기간별 시세 조회에 실패했습니다") from exc
