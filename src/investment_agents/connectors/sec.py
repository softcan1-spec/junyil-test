"""SEC EDGAR submissions and XBRL company-facts client."""

import time
from typing import Any, Self

import httpx


class SecApiError(RuntimeError):
    """A sanitized SEC API or transport error."""


class SecClient:
    """Synchronous SEC client that respects the fair-access request rate."""

    base_url = "https://data.sec.gov/"

    def __init__(
        self,
        user_agent: str,
        *,
        timeout: float = 20.0,
        min_request_interval: float = 0.11,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if "@" not in user_agent or "example.com" in user_agent:
            raise ValueError(
                "SEC User-Agent must identify the application and a real contact email"
            )
        if min_request_interval < 0.1:
            raise ValueError("SEC requests must be limited to no more than 10 per second")
        self._min_request_interval = min_request_interval
        self._last_request_at: float | None = None
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json",
                "Accept-Encoding": "gzip, deflate",
            },
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def normalize_cik(cik: str | int) -> str:
        cik_text = str(cik).strip()
        if not cik_text.isdigit() or len(cik_text) > 10:
            raise ValueError("CIK must contain at most 10 digits")
        return cik_text.zfill(10)

    def _wait_for_rate_limit(self) -> None:
        if self._last_request_at is None:
            return
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self._min_request_interval:
            time.sleep(self._min_request_interval - elapsed)

    def _get_json(self, endpoint: str) -> dict[str, Any]:
        self._wait_for_rate_limit()
        try:
            response = self._client.get(endpoint)
            self._last_request_at = time.monotonic()
        except httpx.RequestError as exc:
            raise SecApiError("SEC EDGAR 서버에 연결하지 못했습니다") from exc

        if not response.is_success:
            raise SecApiError(f"SEC EDGAR HTTP 응답 오류 ({response.status_code})")
        try:
            return response.json()
        except ValueError as exc:
            raise SecApiError("SEC EDGAR에서 JSON이 아닌 응답을 받았습니다") from exc

    def get_submissions(self, cik: str | int) -> dict[str, Any]:
        """Return filer metadata and recent submission history."""

        normalized_cik = self.normalize_cik(cik)
        return self._get_json(f"submissions/CIK{normalized_cik}.json")

    def get_company_facts(self, cik: str | int) -> dict[str, Any]:
        """Return all standardized XBRL facts for one filing entity."""

        normalized_cik = self.normalize_cik(cik)
        return self._get_json(f"api/xbrl/companyfacts/CIK{normalized_cik}.json")
