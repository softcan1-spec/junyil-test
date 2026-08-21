"""External data source adapters."""

from investment_agents.connectors.dart import DartApiError, DartClient
from investment_agents.connectors.fred import FredApiError, FredClient
from investment_agents.connectors.nhplug import NhplugApiError, NhplugMarketClient
from investment_agents.connectors.sec import SecApiError, SecClient
from investment_agents.connectors.sec_dataset import SecFinancialStatementDatasetClient

__all__ = [
    "DartApiError",
    "DartClient",
    "FredApiError",
    "FredClient",
    "NhplugApiError",
    "NhplugMarketClient",
    "SecApiError",
    "SecClient",
    "SecFinancialStatementDatasetClient",
]
