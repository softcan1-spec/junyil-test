"""SEC quarterly Financial Statement Data Set reader.

The implementation follows the SEC's official SUB/NUM/TAG/PRE layout and
filters the quarterly archive to one filer before it enters raw storage.
"""

import csv
import io
import time
import zipfile
from collections.abc import Iterator
from typing import Any, Self

import httpx

from investment_agents.connectors.sec import SecApiError, SecClient


class SecFinancialStatementDatasetClient:
    base_url = "https://www.sec.gov/files/dera/data/financial-statement-data-sets/"

    def __init__(
        self,
        user_agent: str,
        *,
        timeout: float = 60.0,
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
            headers={"User-Agent": user_agent, "Accept": "application/zip"},
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _get_archive(self, year: int, quarter: int) -> bytes:
        if year < 2009:
            raise ValueError("SEC Financial Statement Data Sets start in 2009")
        if quarter not in {1, 2, 3, 4}:
            raise ValueError("SEC dataset quarter must be between 1 and 4")
        if self._last_request_at is not None:
            elapsed = time.monotonic() - self._last_request_at
            if elapsed < self._min_request_interval:
                time.sleep(self._min_request_interval - elapsed)
        try:
            response = self._client.get(f"{year}q{quarter}.zip")
            self._last_request_at = time.monotonic()
        except httpx.RequestError as exc:
            raise SecApiError("SEC 공식 재무 데이터셋에 연결하지 못했습니다") from exc
        if not response.is_success:
            raise SecApiError(f"SEC 공식 재무 데이터셋 HTTP 오류 ({response.status_code})")
        return response.content

    def get_company_dataset(self, *, year: int, quarter: int, cik: str | int) -> dict[str, Any]:
        """Download one quarter and return official rows for a single CIK."""

        normalized_cik = SecClient.normalize_cik(cik)
        try:
            archive = zipfile.ZipFile(io.BytesIO(self._get_archive(year, quarter)))
        except zipfile.BadZipFile as exc:
            raise SecApiError("SEC 공식 재무 데이터셋 ZIP 형식이 올바르지 않습니다") from exc

        with archive:
            submissions = [
                row
                for row in _read_tsv(archive, "sub.txt")
                if _same_cik(row.get("cik"), normalized_cik)
            ]
            accessions = {str(row.get("adsh") or "") for row in submissions}
            numbers = [
                row
                for row in _read_tsv(archive, "num.txt")
                if str(row.get("adsh") or "") in accessions
            ]
            presentations = [
                row
                for row in _read_tsv(archive, "pre.txt")
                if str(row.get("adsh") or "") in accessions
            ]
            used_tags = {
                (str(row.get("tag") or ""), str(row.get("version") or ""))
                for row in numbers
            }
            tags = [
                row
                for row in _read_tsv(archive, "tag.txt")
                if (str(row.get("tag") or ""), str(row.get("version") or ""))
                in used_tags
            ]

        return {
            "dataset": "SEC Financial Statement Data Sets",
            "year": year,
            "quarter": quarter,
            "cik": normalized_cik,
            "sub": submissions,
            "num": numbers,
            "tag": tags,
            "pre": presentations,
        }


def _read_tsv(archive: zipfile.ZipFile, expected_name: str) -> Iterator[dict[str, str]]:
    names = {name.lower(): name for name in archive.namelist()}
    actual_name = names.get(expected_name.lower())
    if actual_name is None:
        raise SecApiError(f"SEC 데이터셋에 {expected_name} 파일이 없습니다")
    with archive.open(actual_name) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        for row in csv.DictReader(text, delimiter="\t"):
            yield dict(row)


def _same_cik(value: str | None, normalized_cik: str) -> bool:
    try:
        return int(str(value)) == int(normalized_cik)
    except (TypeError, ValueError):
        return False
