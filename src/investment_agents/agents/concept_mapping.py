"""Traceable financial-concept resolution across regulator taxonomies."""

from dataclasses import dataclass
from typing import Any

CANONICAL_CONCEPTS = {
    "ifrs-full_Assets": "Assets",
    "us-gaap_Assets": "Assets",
    "ifrs-full_CurrentAssets": "CurrentAssets",
    "us-gaap_AssetsCurrent": "CurrentAssets",
    "ifrs-full_Liabilities": "Liabilities",
    "ifrs-full_CurrentLiabilities": "CurrentLiabilities",
    "ifrs-full_NoncurrentLiabilities": "NoncurrentLiabilities",
    "us-gaap_Liabilities": "Liabilities",
    "ifrs-full_Equity": "Equity",
    "us-gaap_StockholdersEquity": "Equity",
    "ifrs-full_Revenue": "Revenue",
    "ifrs-full_RevenueFromContractsWithCustomers": "Revenue",
    "dart_OperatingIncomeLoss": "OperatingIncome",
    "us-gaap_Revenues": "Revenue",
    "us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax": "Revenue",
    "us-gaap_SalesRevenueNet": "Revenue",
    "ifrs-full_OperatingProfitLoss": "OperatingIncome",
    "us-gaap_OperatingIncomeLoss": "OperatingIncome",
    "ifrs-full_ProfitLoss": "NetIncome",
    "ifrs-full_ProfitLossBeforeTax": "PretaxIncome",
    "ifrs-full_GrossProfit": "GrossProfit",
    "ifrs-full_CostOfSales": "CostOfRevenue",
    "ifrs-full_Inventories": "Inventory",
    "ifrs-full_PropertyPlantAndEquipment": "PropertyPlantEquipment",
    "dart_TotalSellingGeneralAdministrativeExpenses": (
        "SellingGeneralAdministrativeExpense"
    ),
    "us-gaap_NetIncomeLoss": "NetIncome",
    "ifrs-full_CashAndCashEquivalents": "CashAndCashEquivalents",
    "us-gaap_CashAndCashEquivalentsAtCarryingValue": "CashAndCashEquivalents",
    "ifrs-full_CashFlowsFromUsedInOperatingActivities": "OperatingCashFlow",
    "us-gaap_NetCashProvidedByUsedInOperatingActivities": "OperatingCashFlow",
    "ifrs-full_CashFlowsFromUsedInInvestingActivities": "InvestingCashFlow",
    "us-gaap_NetCashProvidedByUsedInInvestingActivities": "InvestingCashFlow",
    "ifrs-full_CashFlowsFromUsedInFinancingActivities": "FinancingCashFlow",
    "us-gaap_NetCashProvidedByUsedInFinancingActivities": "FinancingCashFlow",
}

NO_STANDARD_ACCOUNT_MARKERS = {
    "-표준계정코드 미사용-",
    "-표준계정코드 미사용－",
}


@dataclass(frozen=True)
class ConceptResolution:
    canonical_concept: str
    source_concept: str
    source_label: str | None
    mapping_status: str


def build_dart_taxonomy_index(
    taxonomy_payloads: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Build aliases for OpenDART's official taxonomy identifiers.

    The taxonomy endpoint currently emits ``ifrs_`` identifiers while company
    facts often use ``ifrs-full_``. Both spellings point to the same metadata.
    """

    index: dict[str, dict[str, Any]] = {}
    for payload in taxonomy_payloads:
        for row in payload.get("list", []):
            if not isinstance(row, dict) or not row.get("account_id"):
                continue
            account_id = str(row["account_id"])
            index[account_id] = row
            if account_id.startswith("ifrs_"):
                index[f"ifrs-full_{account_id.removeprefix('ifrs_')}"] = row
    return index


def resolve_dart_concept(
    *,
    account_id: str | None,
    account_name: str | None,
    taxonomy_index: dict[str, dict[str, Any]],
) -> ConceptResolution:
    raw_id = (account_id or "").strip()
    label = (account_name or "").strip() or None

    if not raw_id or raw_id in NO_STANDARD_ACCOUNT_MARKERS or "표준계정코드" in raw_id:
        if label is None:
            raise ValueError("custom DART account requires account name")
        source_concept = f"custom:{label}"
        return ConceptResolution(source_concept, source_concept, label, "custom")

    if raw_id in CANONICAL_CONCEPTS:
        return ConceptResolution(CANONICAL_CONCEPTS[raw_id], raw_id, label, "canonical")

    taxonomy_row = taxonomy_index.get(raw_id)
    if taxonomy_row is not None:
        taxonomy_label = str(
            taxonomy_row.get("label_kor")
            or taxonomy_row.get("label_eng")
            or label
            or ""
        ).strip()
        return ConceptResolution(
            raw_id,
            raw_id,
            taxonomy_label or label,
            "official-taxonomy",
        )

    if raw_id.startswith(("ifrs-full_", "dart_")):
        return ConceptResolution(raw_id, raw_id, label, "standard-unverified")
    return ConceptResolution(raw_id, raw_id, label, "unmapped")


def resolve_sec_concept(
    *,
    taxonomy: str,
    concept_name: str,
    label: str | None,
) -> ConceptResolution:
    source_concept = f"{taxonomy}_{concept_name}"
    canonical = CANONICAL_CONCEPTS.get(source_concept)
    if canonical:
        return ConceptResolution(canonical, source_concept, label, "canonical")
    status = (
        "official-taxonomy"
        if taxonomy in {"us-gaap", "ifrs-full", "dei", "srt"}
        else "unmapped"
    )
    return ConceptResolution(source_concept, source_concept, label, status)
