"""FRED/ALFRED API client with sanitized errors."""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Self

import httpx


class FredApiError(RuntimeError):
    """A sanitized FRED API or transport error."""


class FredClient:
    """Synchronous client for FRED series metadata and observations."""

    base_url = "https://api.stlouisfed.org/fred/"

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if len(api_key) != 32 or not api_key.isalnum() or api_key.lower() != api_key:
            raise ValueError("FRED API key must be 32 lowercase alphanumeric characters")
        self._api_key = api_key
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _get_json(
        self,
        endpoint: str,
        params: Mapping[str, str],
    ) -> dict[str, Any]:
        request_params = {
            "api_key": self._api_key,
            "file_type": "json",
            **params,
        }
        try:
            response = self._client.get(endpoint, params=request_params)
        except httpx.RequestError as exc:
            raise FredApiError("FRED 서버에 연결하지 못했습니다") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise FredApiError(f"FRED HTTP 응답 오류 ({response.status_code})") from exc

        if not response.is_success:
            message = str(payload.get("error_message", "알 수 없는 오류"))
            raise FredApiError(f"FRED 요청 실패 ({response.status_code}): {message}")
        return payload

    def get_series(self, series_id: str) -> dict[str, Any]:
        """Return metadata for one FRED series."""

        payload = self._get_json("series", {"series_id": series_id})
        series = payload.get("seriess", [])
        if not series:
            raise FredApiError(f"FRED 시리즈를 찾지 못했습니다: {series_id}")
        return dict(series[0])

    def get_observations(
        self,
        series_id: str,
        *,
        observation_start: str | None = None,
        observation_end: str | None = None,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
        vintage_dates: Sequence[str] | None = None,
        output_type: int = 1,
        limit: int | None = None,
        sort_order: str = "asc",
    ) -> list[dict[str, Any]]:
        """Return FRED observations, optionally pinned to an ALFRED vintage."""

        if vintage_dates and (realtime_start or realtime_end):
            raise ValueError("vintage_dates cannot be combined with a real-time period")
        if output_type not in {1, 2, 3, 4}:
            raise ValueError("FRED output_type must be between 1 and 4")
        if sort_order not in {"asc", "desc"}:
            raise ValueError("FRED sort_order must be asc or desc")
        for vintage_date in vintage_dates or ():
            date.fromisoformat(vintage_date)

        params = {"series_id": series_id, "sort_order": sort_order}
        optional = {
            "observation_start": observation_start,
            "observation_end": observation_end,
            "realtime_start": realtime_start,
            "realtime_end": realtime_end,
            "vintage_dates": ",".join(vintage_dates) if vintage_dates else None,
            "output_type": str(output_type),
            "limit": str(limit) if limit is not None else None,
        }
        params.update({key: value for key, value in optional.items() if value is not None})
        payload = self._get_json("series/observations", params)
        return list(payload.get("observations", []))

    def get_vintage_dates(
        self,
        series_id: str,
        *,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
        limit: int | None = None,
        sort_order: str = "asc",
    ) -> list[str]:
        """Return dates when a series was first published or revised."""

        if sort_order not in {"asc", "desc"}:
            raise ValueError("FRED sort_order must be asc or desc")
        optional = {
            "realtime_start": realtime_start,
            "realtime_end": realtime_end,
            "limit": str(limit) if limit is not None else None,
        }
        params = {"series_id": series_id, "sort_order": sort_order}
        params.update({key: value for key, value in optional.items() if value is not None})
        payload = self._get_json("series/vintagedates", params)
        return [str(value) for value in payload.get("vintage_dates", [])]
