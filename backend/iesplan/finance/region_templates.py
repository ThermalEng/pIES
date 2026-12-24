"""内置币种无关地区财税模板目录（静态资源，不执行冷启动数据库种子化）。

设计契约：
1. 税率、折旧年限/比例表、残值率与默认税目映射本身不含币种属性；
   内置模板仅维护一份，不按币种复制 `-cny` / `-usd` 模板。
2. 项目选用模板（或创建项目选定地区自动应用）时，以项目结算币种生成具有
   独立稳定唯一 ``profile.id`` 的正式 ``FinanceProfile`` 并随项目包保存，
   避免全局注册表复用冲突或离线项目包跨币种导入冲突。
3. ``project.region``（项目实际所在地）与 ``profile.region``（财税制度所属地区）
   独立保存，允许跨地区组合。
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from iesplan.finance.triplet import (
    CURRENCIES,
    SCHEMA_PROFILE,
    SCHEMA_VERSION,
    FinanceProfile,
    FinanceTripletError,
)


@dataclass(frozen=True, slots=True)
class RegionInfo:
    code: str
    name_zh: str
    name_en: str
    default_currency: str | None
    default_template_id: str

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "name_zh": self.name_zh,
            "name_en": self.name_en,
            "default_currency": self.default_currency,
            "default_template_id": self.default_template_id,
        }


@dataclass(frozen=True, slots=True)
class RegionFinanceTemplate:
    template_id: str
    region: str
    name_zh: str
    name_en: str
    summary_zh: str
    summary_en: str
    default_currency: str | None
    price_basis: str
    uses_schedule_depreciation: bool
    _body: Mapping[str, Any]

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "template_id": self.template_id,
            "region": self.region,
            "name_zh": self.name_zh,
            "name_en": self.name_en,
            "summary_zh": self.summary_zh,
            "summary_en": self.summary_en,
            "default_currency": self.default_currency,
            "price_basis": self.price_basis,
            "uses_schedule_depreciation": self.uses_schedule_depreciation,
        }


def _m(value: str, unit: str = "1") -> dict[str, str]:
    return {"value": value, "unit": unit}


def _zero_pool(currency: str) -> dict[str, Any]:
    return {
        "main_pool": {
            "opening_credit": _m("0", currency),
            "receivable_policy": "end_receivable",
            "refunds": [],
        }
    }


def _op(
    display_name: str,
    vat_rate: str,
    deductible_ratio: str,
    credit_pool: str | None,
    *,
    cit_included: bool = True,
    usage: str | None = None,
    carriers: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "operating",
        "display_name": display_name,
        "vat_rate": _m(vat_rate),
        "deductible_ratio": _m(deductible_ratio),
        "credit_pool": credit_pool,
        "cit_included": cit_included,
    }
    if usage is not None:
        out["usage"] = usage
    if carriers is not None:
        out["carriers"] = list(carriers)
    return out


def _cap_sl(
    display_name: str,
    vat_rate: str,
    deductible_ratio: str,
    credit_pool: str | None,
    life_years: int,
    residual_ratio: str = "0.05",
    salvage_recovery: bool = True,
) -> dict[str, Any]:
    return {
        "kind": "capital",
        "display_name": display_name,
        "vat_rate": _m(vat_rate),
        "deductible_ratio": _m(deductible_ratio),
        "credit_pool": credit_pool,
        "depreciation": {
            "method": "straight_line",
            "life_years": life_years,
            "residual_ratio": _m(residual_ratio),
            "salvage_recovery": salvage_recovery,
        },
    }


def _cap_sched(
    display_name: str,
    vat_rate: str,
    deductible_ratio: str,
    credit_pool: str | None,
    rates: list[str],
    residual_ratio: str = "0",
    salvage_recovery: bool = True,
) -> dict[str, Any]:
    return {
        "kind": "capital",
        "display_name": display_name,
        "vat_rate": _m(vat_rate),
        "deductible_ratio": _m(deductible_ratio),
        "credit_pool": credit_pool,
        "depreciation": {
            "method": "schedule",
            "rates": [_m(r) for r in rates],
            "residual_ratio": _m(residual_ratio),
            "salvage_recovery": salvage_recovery,
        },
    }


# ---------------------------------------------------------------------------
# 6 个内置地区与对应币种无关财税模板
# ---------------------------------------------------------------------------

REGIONS: Final[tuple[RegionInfo, ...]] = (
    RegionInfo("CN-Mainland", "中国大陆", "China (Mainland)", "CNY", "cn-general-industrial"),
    RegionInfo("US", "美国", "United States", "USD", "us-commercial-macrs"),
    RegionInfo("JP", "日本", "Japan", "JPY", "jp-general-industrial"),
    RegionInfo("DE", "德国", "Germany", "EUR", "de-commercial"),
    RegionInfo("GB", "英国", "United Kingdom", "GBP", "gb-commercial"),
    RegionInfo("CUSTOM", "其他 / 自定义", "Other / Custom", None, "intl-pre-tax-benchmark"),
)

_REGION_MAP: Final[dict[str, RegionInfo]] = {r.code: r for r in REGIONS}

_MACRS_5Y_RATES: Final[list[str]] = ["0.20", "0.32", "0.192", "0.1152", "0.1152", "0.0576"]
_MACRS_7Y_RATES: Final[list[str]] = [
    "0.1429",
    "0.2449",
    "0.1749",
    "0.1249",
    "0.0893",
    "0.0892",
    "0.0893",
    "0.0446",
]

BUILTIN_REGION_TEMPLATES: Final[tuple[RegionFinanceTemplate, ...]] = (
    RegionFinanceTemplate(
        template_id="cn-general-industrial",
        region="CN-Mainland",
        name_zh="中国一般工商业",
        name_en="China General Industrial & Commercial",
        summary_zh="含税口径；电力 13%、气热 9%、运维 6%、附加税 12%、所得税 25%",
        summary_en="Tax-inclusive; VAT 13% power / 9% gas-heat / 6% O&M, surtax 12%, CIT 25%",
        default_currency="CNY",
        price_basis="tax_inclusive",
        uses_schedule_depreciation=False,
        _body={
            "has_pool": True,
            "tax_categories": {
                "power_trade": _op(
                    "电力购售交易 (13%)", "0.13", "1", "main_pool",
                    usage="energy", carriers=["electricity"],
                ),
                "gas_heat_trade": _op(
                    "燃气与热力购售 (9%)", "0.09", "1", "main_pool",
                    usage="energy", carriers=["gas", "heat", "cooling", "steam"],
                ),
                "om_service": _op("日常运维服务 (6%)", "0.06", "1", "main_pool", usage="maintenance"),
                "equip_capex": _cap_sl("设备投资折旧 (13%, 20年)", "0.13", "1", "main_pool", 20, "0.05"),
                "overhaul_10y": _cap_sl("设备大修更换 (13%, 10年)", "0.13", "1", "main_pool", 10, "0", False),
            },
            "default_tax_categories": {
                "energy_default": "power_trade",
                "energy_by_carrier": {
                    "electricity": "power_trade",
                    "gas": "gas_heat_trade",
                    "heat": "gas_heat_trade",
                },
                "maintenance": "om_service",
                "overhaul": "overhaul_10y",
                "construction": "equip_capex",
            },
            "surtaxes": {
                "urban_maintenance": {
                    "display_name": "城市维护建设税 (7%)",
                    "axis": "tax_month",
                    "base_pool": "main_pool",
                    "rate": _m("0.07"),
                    "payment_lag": 0,
                    "cit_deductible": True,
                },
                "education_surcharge": {
                    "display_name": "教育费附加 (3%)",
                    "axis": "tax_month",
                    "base_pool": "main_pool",
                    "rate": _m("0.03"),
                    "payment_lag": 0,
                    "cit_deductible": True,
                },
                "local_education": {
                    "display_name": "地方教育附加 (2%)",
                    "axis": "tax_month",
                    "base_pool": "main_pool",
                    "rate": _m("0.02"),
                    "payment_lag": 0,
                    "cit_deductible": True,
                },
            },
            "income_tax": {"enabled": True, "rate": _m("0.25"), "loss_carryforward_years": 5},
        },
    ),
    RegionFinanceTemplate(
        template_id="us-commercial-macrs",
        region="US",
        name_zh="美国工商业（含 MACRS）",
        name_en="US Commercial (MACRS)",
        summary_zh="不含税口径；无池州销售税 7%（仅采购/建设）、售电 0%、MACRS 5/7年、联邦所得税 21%",
        summary_en="Tax-exclusive; pool-less 7% sales tax (purchase/capex), 0% sale, MACRS 5/7y, CIT 21%",
        default_currency="USD",
        price_basis="tax_exclusive",
        uses_schedule_depreciation=True,
        _body={
            "has_pool": False,
            "tax_categories": {
                "energy_purchase_tax": _op("能源采购销售税 (7%)", "0.07", "0", None, usage="energy"),
                "energy_sale_exempt": _op("能源外售免税 (0%)", "0", "0", None, usage="energy"),
                "om_expense": _op("日常运维费用 (0%)", "0", "0", None, usage="maintenance"),
                "macrs_5y": _cap_sched(
                    "设备投资 MACRS 5年 (7%销售税)", "0.07", "0", None, _MACRS_5Y_RATES, "0", True
                ),
                "macrs_7y": _cap_sched(
                    "设备投资 MACRS 7年 (7%销售税)", "0.07", "0", None, _MACRS_7Y_RATES, "0", True
                ),
            },
            "default_tax_categories": {
                "energy_default": "energy_purchase_tax",
                "energy_sale_by_carrier": {
                    "electricity": "energy_sale_exempt",
                    "gas": "energy_sale_exempt",
                    "heat": "energy_sale_exempt",
                },
                "maintenance": "om_expense",
                "construction": "macrs_5y",
            },
            "surtaxes": {},
            "income_tax": {"enabled": True, "rate": _m("0.21"), "loss_carryforward_years": 20},
        },
    ),
    RegionFinanceTemplate(
        template_id="jp-general-industrial",
        region="JP",
        name_zh="日本一般工商业",
        name_en="Japan General Industrial",
        summary_zh="不含税口径；消费税 10%、直线折旧 15年、法人税 23.2%（10年亏损结转）",
        summary_en="Tax-exclusive; JCT 10%, 15y straight-line depreciation, CIT 23.2% (10y carryforward)",
        default_currency="JPY",
        price_basis="tax_exclusive",
        uses_schedule_depreciation=False,
        _body={
            "has_pool": True,
            "tax_categories": {
                "energy_jct": _op("能源购售消费税 (10%)", "0.10", "1", "main_pool", usage="energy"),
                "om_jct": _op("日常运维消费税 (10%)", "0.10", "1", "main_pool", usage="maintenance"),
                "equip_capex": _cap_sl("设备投资折旧 (10%, 15年)", "0.10", "1", "main_pool", 15, "0.05"),
                "overhaul_capex": _cap_sl(
                    "设备大修折旧 (10%, 10年)", "0.10", "1", "main_pool", 10, "0", False
                ),
            },
            "default_tax_categories": {
                "energy_default": "energy_jct",
                "maintenance": "om_jct",
                "overhaul": "overhaul_capex",
                "construction": "equip_capex",
            },
            "surtaxes": {},
            "income_tax": {"enabled": True, "rate": _m("0.232"), "loss_carryforward_years": 10},
        },
    ),
    RegionFinanceTemplate(
        template_id="de-commercial",
        region="DE",
        name_zh="德国工商业",
        name_en="Germany Commercial",
        summary_zh="不含税口径；增值税 19%、直线折旧 20年、综合企业所得税 30%",
        summary_en="Tax-exclusive; VAT 19%, 20y straight-line depreciation, combined CIT 30%",
        default_currency="EUR",
        price_basis="tax_exclusive",
        uses_schedule_depreciation=False,
        _body={
            "has_pool": True,
            "tax_categories": {
                "energy_vat": _op("能源购售增值税 (19%)", "0.19", "1", "main_pool", usage="energy"),
                "om_vat": _op("日常运维增值税 (19%)", "0.19", "1", "main_pool", usage="maintenance"),
                "equip_capex": _cap_sl("设备投资折旧 (19%, 20年)", "0.19", "1", "main_pool", 20, "0"),
                "overhaul_capex": _cap_sl(
                    "设备大修折旧 (19%, 10年)", "0.19", "1", "main_pool", 10, "0", False
                ),
            },
            "default_tax_categories": {
                "energy_default": "energy_vat",
                "maintenance": "om_vat",
                "overhaul": "overhaul_capex",
                "construction": "equip_capex",
            },
            "surtaxes": {},
            "income_tax": {"enabled": True, "rate": _m("0.30"), "loss_carryforward_years": 20},
        },
    ),
    RegionFinanceTemplate(
        template_id="gb-commercial",
        region="GB",
        name_zh="英国工商业",
        name_en="United Kingdom Commercial",
        summary_zh="不含税口径；增值税 20%、直线折旧 20年、公司所得税 25%",
        summary_en="Tax-exclusive; VAT 20%, 20y straight-line depreciation, CIT 25%",
        default_currency="GBP",
        price_basis="tax_exclusive",
        uses_schedule_depreciation=False,
        _body={
            "has_pool": True,
            "tax_categories": {
                "energy_vat": _op("能源购售增值税 (20%)", "0.20", "1", "main_pool", usage="energy"),
                "om_vat": _op("日常运维增值税 (20%)", "0.20", "1", "main_pool", usage="maintenance"),
                "equip_capex": _cap_sl("设备投资折旧 (20%, 20年)", "0.20", "1", "main_pool", 20, "0"),
                "overhaul_capex": _cap_sl(
                    "设备大修折旧 (20%, 10年)", "0.20", "1", "main_pool", 10, "0", False
                ),
            },
            "default_tax_categories": {
                "energy_default": "energy_vat",
                "maintenance": "om_vat",
                "overhaul": "overhaul_capex",
                "construction": "equip_capex",
            },
            "surtaxes": {},
            "income_tax": {"enabled": True, "rate": _m("0.25"), "loss_carryforward_years": 20},
        },
    ),
    RegionFinanceTemplate(
        template_id="intl-pre-tax-benchmark",
        region="CUSTOM",
        name_zh="通用税前经济评价",
        name_en="Generic Pre-Tax Benchmark",
        summary_zh="不含税口径；零增值税、无所得税，适用于跨国快速税前对比",
        summary_en="Tax-exclusive; zero VAT and no income tax for pre-tax benchmarking",
        default_currency=None,
        price_basis="tax_exclusive",
        uses_schedule_depreciation=False,
        _body={
            "has_pool": False,
            "tax_categories": {
                "energy_pretax": _op("能源购售（税前）", "0", "0", None, cit_included=False, usage="energy"),
                "om_pretax": _op("运维费用（税前）", "0", "0", None, cit_included=False, usage="maintenance"),
                "capex_pretax": _cap_sl("建设投资（税前, 20年）", "0", "0", None, 20, "0"),
            },
            "default_tax_categories": {
                "energy_default": "energy_pretax",
                "maintenance": "om_pretax",
                "construction": "capex_pretax",
            },
            "surtaxes": {},
            "income_tax": {"enabled": False, "rate": _m("0"), "loss_carryforward_years": 0},
        },
    ),
)

_TEMPLATE_MAP: Final[dict[str, RegionFinanceTemplate]] = {
    t.template_id: t for t in BUILTIN_REGION_TEMPLATES
}


def list_region_catalog() -> list[dict[str, object]]:
    return [r.to_dict() for r in REGIONS]


def get_region_info(region_code: str) -> RegionInfo | None:
    return _REGION_MAP.get(region_code)


def list_region_templates(*, region: str | None = None) -> list[dict[str, object]]:
    items = BUILTIN_REGION_TEMPLATES
    if region is not None:
        items = tuple(t for t in items if t.region == region or t.region == "CUSTOM")
    return [t.to_summary_dict() for t in items]


def get_region_template(template_id: str) -> RegionFinanceTemplate:
    tpl = _TEMPLATE_MAP.get(template_id)
    if tpl is None:
        raise FinanceTripletError(f"未知的内置地区财税模板: {template_id!r}")
    return tpl


def instantiate_region_template(
    template_id: str,
    *,
    currency: str,
    base_year: int,
    profile_id: str | None = None,
) -> FinanceProfile:
    """按项目结算币种实例化内置模板为独立稳定唯一 ID 的正式 FinanceProfile。"""
    if currency not in CURRENCIES:
        raise FinanceTripletError(f"不支持的结算币种: {currency!r}")
    tpl = get_region_template(template_id)
    if profile_id is None:
        slug = template_id.replace("-", "_")
        token = secrets.token_hex(6)
        profile_id = f"tpl.{slug}.{currency.lower()}.{token}"
    body = tpl._body
    income_tax = dict(body["income_tax"])
    income_tax["opening_losses"] = []
    doc: dict[str, Any] = {
        "schema": SCHEMA_PROFILE,
        "schema_version": SCHEMA_VERSION,
        "profile": {
            "id": profile_id,
            "region": tpl.region,
            "currency": currency,
            "base_year": base_year,
            "price_basis": tpl.price_basis,
        },
        "credit_pools": _zero_pool(currency) if body["has_pool"] else {},
        "tax_categories": body["tax_categories"],
        "default_tax_categories": body["default_tax_categories"],
        "surtaxes": body["surtaxes"],
        "income_tax": income_tax,
        "net_cashflows": {},
    }
    return FinanceProfile.from_dict(doc)


__all__ = [
    "BUILTIN_REGION_TEMPLATES",
    "REGIONS",
    "RegionFinanceTemplate",
    "RegionInfo",
    "get_region_info",
    "get_region_template",
    "instantiate_region_template",
    "list_region_catalog",
    "list_region_templates",
]
