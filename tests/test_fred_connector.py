import httpx
import pytest

from investment_agents.connectors import FredApiError, FredClient


def test_get_series_calls_fred_with_json_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/fred/series"
        assert request.url.params["api_key"] == "a" * 32
        assert request.url.params["file_type"] == "json"
        assert request.url.params["series_id"] == "GDP"
        return httpx.Response(200, json={"seriess": [{"id": "GDP", "title": "GDP"}]})

    with FredClient("a" * 32, transport=httpx.MockTransport(handler)) as client:
        series = client.get_series("GDP")

    assert series["id"] == "GDP"


def test_observations_support_vintage_dates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/fred/series/observations"
        assert request.url.params["realtime_start"] == "2020-01-01"
        assert request.url.params["realtime_end"] == "2020-01-01"
        return httpx.Response(
            200,
            json={"observations": [{"date": "2019-10-01", "value": "21751.238"}]},
        )

    with FredClient("a" * 32, transport=httpx.MockTransport(handler)) as client:
        observations = client.get_observations(
            "GDP",
            realtime_start="2020-01-01",
            realtime_end="2020-01-01",
        )

    assert observations[0]["date"] == "2019-10-01"


def test_observations_support_explicit_alfred_vintage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["vintage_dates"] == "2020-01-01"
        assert request.url.params["output_type"] == "1"
        return httpx.Response(
            200,
            json={
                "observations": [
                    {
                        "date": "2019-10-01",
                        "realtime_start": "2020-01-01",
                        "realtime_end": "2020-01-01",
                        "value": "21751.238",
                    }
                ]
            },
        )

    with FredClient("a" * 32, transport=httpx.MockTransport(handler)) as client:
        observations = client.get_observations(
            "GDP",
            vintage_dates=["2020-01-01"],
            output_type=1,
        )

    assert observations[0]["realtime_start"] == "2020-01-01"


def test_observations_reject_mixed_vintage_modes() -> None:
    with FredClient("a" * 32) as client, pytest.raises(ValueError, match="cannot be combined"):
        client.get_observations(
            "GDP",
            realtime_start="2020-01-01",
            vintage_dates=["2020-01-01"],
        )


def test_get_vintage_dates_calls_official_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/fred/series/vintagedates"
        return httpx.Response(200, json={"vintage_dates": ["2019-12-20", "2020-01-30"]})

    with FredClient("a" * 32, transport=httpx.MockTransport(handler)) as client:
        dates = client.get_vintage_dates("GDP")

    assert dates == ["2019-12-20", "2020-01-30"]


def test_fred_error_does_not_include_secret_key() -> None:
    secret = "s" * 32
    transport = httpx.MockTransport(
        lambda _: httpx.Response(400, json={"error_message": "Bad Request"})
    )

    with (
        FredClient(secret, transport=transport) as client,
        pytest.raises(FredApiError) as error,
    ):
        client.get_series("INVALID")

    assert secret not in str(error.value)
