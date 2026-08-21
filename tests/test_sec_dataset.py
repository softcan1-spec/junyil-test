import io
import zipfile

import httpx

from investment_agents.connectors import SecFinancialStatementDatasetClient


def _archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "sub.txt",
            "adsh\tcik\tname\n"
            "0000320193-26-000001\t320193\tApple Inc.\n"
            "0000000001-26-000001\t1\tOther Inc.\n",
        )
        archive.writestr(
            "num.txt",
            "adsh\ttag\tversion\tddate\tqtrs\tuom\tsegments\tcoreg\tvalue\n"
            "0000320193-26-000001\tRevenues\tus-gaap/2026\t20251231\t1\tUSD\t\t\t100\n"
            "0000000001-26-000001\tAssets\tus-gaap/2026\t20251231\t0\tUSD\t\t\t5\n",
        )
        archive.writestr(
            "tag.txt",
            "tag\tversion\tcustom\tlabel\n"
            "Revenues\tus-gaap/2026\t0\tRevenue\n"
            "Assets\tus-gaap/2026\t0\tAssets\n",
        )
        archive.writestr(
            "pre.txt",
            "adsh\treport\tline\tstmt\ttag\tversion\n"
            "0000320193-26-000001\t1\t1\tIS\tRevenues\tus-gaap/2026\n",
        )
    return buffer.getvalue()


def test_sec_dataset_client_filters_official_archive_to_one_cik() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/2026q1.zip")
        assert request.headers["user-agent"] == "test-app admin@test.dev"
        return httpx.Response(200, content=_archive())

    with SecFinancialStatementDatasetClient(
        "test-app admin@test.dev",
        transport=httpx.MockTransport(handler),
    ) as client:
        payload = client.get_company_dataset(year=2026, quarter=1, cik="320193")

    assert payload["cik"] == "0000320193"
    assert len(payload["sub"]) == 1
    assert len(payload["num"]) == 1
    assert len(payload["tag"]) == 1
    assert payload["num"][0]["tag"] == "Revenues"
