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
    amount_basis,
    category_tax_factors,
    evaluate_payback,
    evaluate_project_investment,
    evaluate_tiered_bill,
    income_tax_payable,
    settle_vat_period,
    split_tax_amount,
    straight_line_period_amount,
    use_losses,
    vat_gross_factor,
    vat_gross_split_factor,
)
from .metrics import (
    IRRStatus,
    build_equity_cashflows,
    build_project_cashflows,
    cashflow_irr,
    cashflow_zero_tolerance,
    equity_irr,
    npv,
    project_irr,
    project_npv,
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
    "amount_basis",
    "build_equity_cashflows",
    "build_project_cashflows",
    "cashflow_irr",
    "cashflow_zero_tolerance",
    "category_tax_factors",
    "equity_irr",
    "evaluate_payback",
    "evaluate_project_investment",
    "evaluate_tiered_bill",
    "income_tax_payable",
    "npv",
    "project_irr",
    "project_npv",
    "settle_vat_period",
    "split_tax_amount",
    "straight_line_period_amount",
    "use_losses",
    "vat_gross_factor",
    "vat_gross_split_factor",
]
