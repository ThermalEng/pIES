"""Single-source pure financial math rules shared by official pIES plugins.

Contains ONLY pure mathematical formulas (tax splitting, VAT period settlement,
loss carryforward, income tax, straight-line depreciation, NPV/IRR/payback).
Zero platform parsers, unit engines, AST compilers, or graph builders.
"""

from __future__ import annotations

from .finance_rules import (
    EVALUATION_SCHEMA,
    EVALUATION_VERSION,
    EvaluationYearRow,
    IRREvaluationStatus,
    LossBalance,
    LossUseResult,
    PaybackStatus,
    ProjectEvaluation,
    TaxSplit,
    VatSettlement,
    category_tax_factors,
    evaluate_payback,
    evaluate_project_investment,
    evaluate_tiered_bill,
    income_tax_payable,
    schedule_period_amount,
    settle_vat_period,
    split_tax_amount,
    straight_line_period_amount,
    use_losses,
)
from .metrics import (
    IRRStatus,
    cashflow_irr,
    cashflow_zero_tolerance,
)

__all__ = [
    "EVALUATION_SCHEMA",
    "EVALUATION_VERSION",
    "EvaluationYearRow",
    "IRREvaluationStatus",
    "IRRStatus",
    "LossBalance",
    "LossUseResult",
    "PaybackStatus",
    "ProjectEvaluation",
    "TaxSplit",
    "VatSettlement",
    "cashflow_irr",
    "cashflow_zero_tolerance",
    "category_tax_factors",
    "evaluate_payback",
    "evaluate_project_investment",
    "evaluate_tiered_bill",
    "income_tax_payable",
    "schedule_period_amount",
    "settle_vat_period",
    "split_tax_amount",
    "straight_line_period_amount",
    "use_losses",
]
