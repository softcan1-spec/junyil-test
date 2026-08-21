"""OpenDART API client.

The authentication key is only added at request time. It is never included in
our exception messages, which prevents accidental leakage through application logs.
"""

from collections.abc import Mapping
from typing import Any, Self

import httpx


class DartApiError(RuntimeError):
    """A sanitized OpenDART API or transport error."""

    def __init__(self, status: str, message: str) -> None:
        self.status = status
        self.api_message = message
        super().__init__(f"OpenDART request failed ({status}): {message}")


class DartClient:
    """Small synchronous client for the OpenDART JSON endpoints."""

    base_url = "https://opendart.fss.or.kr/api/"
    taxonomy_statement_types = frozenset({"BS1", "IS1", "CIS1", "CF1", "SCE1"})
    report_codes = frozenset({"11011", "11012", "11013", "11014"})

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if len(api_key) != 40:
            raise ValueError("OpenDART API key must contain exactly 40 characters")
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
        params: Mapping[str, str] | None = None,
        *,
        no_data_is_empty: bool = False,
    ) -> dict[str, Any]:
        request_params = {"crtfc_key": self._api_key, **(params or {})}
        try:
            response = self._client.get(endpoint, params=request_params)
        except httpx.RequestError as exc:
            raise DartApiError("transport", "OpenDART 서버에 연결하지 못했습니다") from exc

        if not response.is_success:
            raise DartApiError(f"http-{response.status_code}", "HTTP 응답 오류")

        try:
            payload = response.json()
        except ValueError as exc:
            raise DartApiError("invalid-json", "JSON이 아닌 응답을 받았습니다") from exc

        status = str(payload.get("status", ""))
        if status == "013" and no_data_is_empty:
            return {**payload, "list": []}
        if status != "000":
            raise DartApiError(status or "unknown", str(payload.get("message", "알 수 없는 오류")))
        return payload

    def get_company(self, corp_code: str) -> dict[str, Any]:
        """Return company metadata for an eight-digit DART corporation code."""

        if len(corp_code) != 8 or not corp_code.isdigit():
            raise ValueError("corp_code must be an eight-digit string")
        return self._get_json("company.json", {"corp_code": corp_code})

    def list_filings(
        self,
        *,
        corp_code: str,
        begin_date: str,
        end_date: str,
        page_count: int = 100,
    ) -> list[dict[str, Any]]:
        """Return disclosures filed in the requested inclusive date range."""

        payload = self._get_json(
            "list.json",
            {
                "corp_code": corp_code,
                "bgn_de": begin_date,
                "end_de": end_date,
                "page_count": str(page_count),
            },
            no_data_is_empty=True,
        )
        return list(payload.get("list", []))

    def get_financial_statements(
        self,
        *,
        corp_code: str,
        business_year: int,
        report_code: str = "11011",
        statement_scope: str = "CFS",
    ) -> list[dict[str, Any]]:
        """Return major accounts from annual/quarterly financial statements.

        report_code defaults to 11011 (annual report), and statement_scope to
        CFS (consolidated financial statements).
        """

        self._validate_period_request(corp_code, business_year, report_code)
        payload = self._get_json(
            "fnlttSinglAcntAll.json",
            {
                "corp_code": corp_code,
                "bsns_year": str(business_year),
                "reprt_code": report_code,
                "fs_div": statement_scope,
            },
            no_data_is_empty=True,
        )
        return list(payload.get("list", []))

    def get_share_counts(
        self, *, corp_code: str, business_year: int, report_code: str = "11011"
    ) -> list[dict[str, Any]]:
        """Return issued, treasury, and circulating share counts."""

        return self._get_periodic_report_rows(
            "stockTotqySttus.json", corp_code, business_year, report_code
        )

    def get_dividends(
        self, *, corp_code: str, business_year: int, report_code: str = "11011"
    ) -> list[dict[str, Any]]:
        """Return dividend disclosures from a periodic report."""

        return self._get_periodic_report_rows(
            "alotMatter.json", corp_code, business_year, report_code
        )

    def get_capital_changes(
        self, *, corp_code: str, business_year: int, report_code: str = "11011"
    ) -> list[dict[str, Any]]:
        """Return capital increases and reductions from a periodic report."""

        return self._get_periodic_report_rows(
            "irdsSttus.json", corp_code, business_year, report_code
        )

    def _get_periodic_report_rows(
        self, endpoint: str, corp_code: str, business_year: int, report_code: str
    ) -> list[dict[str, Any]]:
        self._validate_period_request(corp_code, business_year, report_code)
        payload = self._get_json(
            endpoint,
            {
                "corp_code": corp_code,
                "bsns_year": str(business_year),
                "reprt_code": report_code,
            },
            no_data_is_empty=True,
        )
        return list(payload.get("list", []))

    def _validate_period_request(
        self, corp_code: str, business_year: int, report_code: str
    ) -> None:
        if len(corp_code) != 8 or not corp_code.isdigit():
            raise ValueError("corp_code must be an eight-digit string")
        if business_year < 2015:
            raise ValueError("OpenDART periodic data is available from 2015")
        if report_code not in self.report_codes:
            raise ValueError(f"unsupported DART report code: {report_code}")

    def get_xbrl_taxonomy(self, statement_type: str) -> list[dict[str, Any]]:
        """Return OpenDART's official taxonomy template for one statement type."""

        if statement_type not in self.taxonomy_statement_types:
            raise ValueError(f"unsupported DART taxonomy statement type: {statement_type}")
        payload = self._get_json(
            "xbrlTaxonomy.json",
            {"sj_div": statement_type},
            no_data_is_empty=True,
        )
        return list(payload.get("list", []))
