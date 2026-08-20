import httpx
import pytest

from investment_agents.connectors import SecApiError, SecClient


def test_get_submissions_normalizes_cik_and_declares_user_agent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/submissions/CIK0000320193.json"
        assert request.headers["user-agent"] == "test-app admin@test.dev"
        return httpx.Response(200, json={"cik": "0000320193", "name": "Apple Inc."})

    with SecClient(
        "test-app admin@test.dev",
        min_request_interval=0.1,
        transport=httpx.MockTransport(handler),
    ) as client:
        submissions = client.get_submissions("320193")

    assert submissions["name"] == "Apple Inc."


def test_get_company_facts_uses_official_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/xbrl/companyfacts/CIK0000320193.json"
        return httpx.Response(200, json={"cik": 320193, "facts": {"us-gaap": {}}})

    with SecClient(
        "test-app admin@test.dev",
        min_request_interval=0.1,
        transport=httpx.MockTransport(handler),
    ) as client:
        facts = client.get_company_facts(320193)

    assert "us-gaap" in facts["facts"]


def test_sec_rejects_unidentified_user_agent() -> None:
    with pytest.raises(ValueError, match="real contact email"):
        SecClient("investment-agents contact@example.com")


def test_sec_error_does_not_include_contact_details() -> None:
    contact = "test-app admin@test.dev"
    transport = httpx.MockTransport(lambda _: httpx.Response(403))

    with (
        SecClient(contact, min_request_interval=0.1, transport=transport) as client,
        pytest.raises(SecApiError) as error,
    ):
        client.get_submissions("320193")

    assert contact not in str(error.value)
