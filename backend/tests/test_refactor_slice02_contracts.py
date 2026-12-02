"""解耦重构切片 2：九域公开 contract 契约测试。

覆盖 audit/project/identity/dataset/configuration/tasks/results/package/model：
- 门面可导入且 `__all__` 与导出一致；
- 全部 Record 为 frozen dataclass（跨模块只传不可变值）；
- 领域错误复用 core 基类诊断码（不新增码）；
- 源码纯度：不导入 ORM/services/application/api/worker/engines，
  无 commit/rollback 调用；contracts.py 只依赖标准库与 core。

说明：各域 `*Repository` Protocol 已删除——生产代码中
无真实端口注入消费（仅门面 re-export 与存在性断言引用），
不再保留无消费者抽象。
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path

import pytest

import iesplan.audit as audit
import iesplan.configuration as configuration
import iesplan.dataset as dataset
import iesplan.identity as identity
import iesplan.model as model
import iesplan.package as package
import iesplan.project as project
import iesplan.results as results
import iesplan.tasks as tasks
from iesplan.core.errors import ConflictError, NotFoundError

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_PKG_ROOT = _BACKEND_DIR / "iesplan"

_DOMAIN_FACADES = {
    "audit": audit,
    "project": project,
    "identity": identity,
    "dataset": dataset,
    "configuration": configuration,
    "tasks": tasks,
    "results": results,
    "package": package,
    "model": model,
}

_ERROR_BASES = {
    "NotFound": NotFoundError,
    "Conflict": ConflictError,
}

#: 域源码中禁止出现的跨层导入前缀（本域 contracts 模块自身除外，见纯度测试）。
#: iesplan.db 不在此列：它是 Base/无状态列基元的基础设施宿主（Wave 2 起顶层
#: 混合 models/ 已删除），域 persistence 复用其声明基元不构成跨域访问；
#: 连接获取（下 _DB_CONNECTION_NAMES）另行禁止。
_BANNED_PREFIXES = (
    "iesplan.models",
    "iesplan.services",
    "iesplan.application",
    "iesplan.api",
    "iesplan.worker",
    "iesplan.engines",
    "iesplan.devices",
    "iesplan.assembly",
    "iesplan.finance",
    "iesplan.analysis",
    "iesplan.storage",
    "iesplan.metrics",
    "iesplan.planning",
)

#: 域源码禁止从 iesplan.db 获取连接/会话/引擎（连接只归 bootstrap 装配与
#: 调用方传入的 session_factory；声明基元 Base/列类型允许）。
_DB_CONNECTION_NAMES = frozenset({"SessionLocal", "get_db", "init_db", "engine"})


def _db_connection_violation(mod: str, names: list[str]) -> str | None:
    """判定对 iesplan.db 的导入是否为连接获取；返回违规名或 None。"""
    if mod != "iesplan.db":
        return None
    for name in names:
        if name in _DB_CONNECTION_NAMES:
            return name
    return None


def _public_names(module) -> dict[str, object]:
    return {name: getattr(module, name) for name in module.__all__}


def test_domain_facades_export_contracts():
    """九域门面可导入，__all__ 非空且全部可解析，含 contract 记录与领域错误。"""
    for domain, facade in _DOMAIN_FACADES.items():
        assert facade.__all__, f"{domain} 门面 __all__ 为空"
        exported = _public_names(facade)
        names = set(exported)
        assert any(n.endswith("Record") or n.endswith("Page") for n in names), (
            f"{domain} 未导出 contract 记录"
        )
        assert any(n.endswith("Error") for n in names), f"{domain} 未导出领域错误"


def test_contract_records_are_frozen():
    """全部公开记录为 frozen dataclass（slots 可选，不强制）。"""
    checked = 0
    for domain, facade in _DOMAIN_FACADES.items():
        for name, obj in _public_names(facade).items():
            if not (name.endswith("Record") or name.endswith("Page")):
                continue
            assert dataclasses.is_dataclass(obj), f"{domain}.{name} 不是 dataclass"
            assert obj.__dataclass_params__.frozen, f"{domain}.{name} 必须 frozen"
            checked += 1
    assert checked >= 20, f"公开记录过少({checked})，契约疑似缺失"


def test_calc_snapshot_record_freezes_nested_values():
    """任务快照公开记录不与调用方共享可变容器。"""
    raw = {"params": {"series": [1, 2]}}
    record = tasks.CalcSnapshotRecord(
        id=1,
        project_version_id=2,
        dataset_version_ids=(3,),
        calc_config_snapshot=raw,
        random_seed=4,
        schema_version=tasks.SNAPSHOT_SCHEMA_VERSION,
        result_adapter="ies.result_adapter.milp_standard@1.0.0",
        executor="ies.executor.local_docker@1.0.0",
        device_models={},
        evaluation={
            "evaluation_years": 1,
            "discount_rate": 0.08,
            "confirmed_by": 7,
            "confirmed_at": "2026-10-09T00:00:00+00:00",
        },
    )
    raw["params"]["series"].append(5)
    assert record.calc_config_snapshot["params"]["series"] == (1, 2)
    with pytest.raises(TypeError):
        record.calc_config_snapshot["params"] = {}  # type: ignore[index]


def test_calc_snapshot_record_requires_version_and_execution_refs():
    """快照版本、执行引用、逐实例设备贡献与顶层评价确认块为无默认必填(与持久化非空列一致, 无运行期复核)。"""
    required = {
        name: field
        for name, field in (
            (f.name, f) for f in dataclasses.fields(tasks.CalcSnapshotRecord)
        )
        if name in ("schema_version", "result_adapter", "executor", "device_models", "evaluation")
    }
    assert set(required) == {"schema_version", "result_adapter", "executor", "device_models", "evaluation"}
    for name, field in required.items():
        if name not in ("device_models", "evaluation"):
            assert field.type == "str", f"{name} 必须为必填 str"
        assert field.default is dataclasses.MISSING, f"{name} 不得带默认值"
        assert field.default_factory is dataclasses.MISSING, f"{name} 不得带默认工厂"
    with pytest.raises(TypeError):
        tasks.CalcSnapshotRecord(  # type: ignore[call-arg]
            id=1,
            project_version_id=2,
            dataset_version_ids=(3,),
            calc_config_snapshot={},
            random_seed=4,
        )


def test_domain_errors_reuse_base_codes():
    """领域错误继承 core 基类且不新增诊断码（诊断码登记在切片外管理）。"""
    checked = 0
    for domain, facade in _DOMAIN_FACADES.items():
        for name, obj in _public_names(facade).items():
            if not (name.endswith("Error") and inspect.isclass(obj)):
                continue
            for suffix, base in _ERROR_BASES.items():
                if suffix in name:
                    assert issubclass(obj, base), f"{domain}.{name} 必须继承 {base.__name__}"
                    assert obj.code == base.code, f"{domain}.{name} 不得新增诊断码"
                    checked += 1
                    break
    assert checked >= 7, f"领域错误过少({checked})"


def _iter_domain_files():
    for domain in _DOMAIN_FACADES:
        for path in sorted((_PKG_ROOT / domain).rglob("*.py")):
            yield domain, path


#: 仅承认两类公开不可变跨域复用；不允许引入整个子模块/域，
#: 不允许其他文件或任意财务业务函数。实际域业务依赖继续交由本门禁阻断。
_APPROVED_TASK_FINANCE_TYPES = frozenset({
    "ConstructionPayment", "EvaluationInput", "MaintenanceExpense",
    "MaintenanceUnitCost", "ScaleUnitCostTerm", "CostComponentShareTerm",
})
_APPROVED_RESULTS_METRICS_NAMES = frozenset({
    "FinancialValidity", "IRRStatus", "OptimalityValidity",
    "PhysicalValidity", "ReliabilityStatus", "ValidityLevel",
    "financial_validity_from_irr", "from_db_value",
    "summarize_four_dimensions",
})


def _is_approved_public_contract_import(
    domain: str, path: Path, node: ast.AST,
) -> bool:
    if (
        not isinstance(node, ast.ImportFrom)
        or node.level != 0
        or not node.names
        or any(alias.name == "*" for alias in node.names)
    ):
        return False
    if (
        domain == "tasks"
        and path.relative_to(_PKG_ROOT).as_posix() == "tasks/contracts.py"
        and node.module == "iesplan.finance"
    ):
        return all(alias.name in _APPROVED_TASK_FINANCE_TYPES for alias in node.names)
    if (
        domain == "results"
        and path.relative_to(_PKG_ROOT).as_posix() == "results/rules.py"
        and node.module == "iesplan.metrics"
    ):
        return all(alias.name in _APPROVED_RESULTS_METRICS_NAMES for alias in node.names)
    return False


def test_approved_cross_domain_contract_imports_are_narrow() -> None:
    """Only the actual owner, public facade and approved names can bypass purity."""
    task_path = _PKG_ROOT / "tasks/contracts.py"
    results_path = _PKG_ROOT / "results/rules.py"
    def accepted(domain: str, path: Path, source: str) -> bool:
        node = ast.parse(source).body[0]
        return _is_approved_public_contract_import(domain, path, node)

    assert accepted("tasks", task_path,
                    "from iesplan.finance import ConstructionPayment, EvaluationInput, MaintenanceExpense, "
                    "MaintenanceUnitCost, ScaleUnitCostTerm, CostComponentShareTerm")
    from iesplan import finance
    for name in _APPROVED_TASK_FINANCE_TYPES:
        value_type = getattr(finance, name)
        assert dataclasses.is_dataclass(value_type)
        assert value_type.__dataclass_params__.frozen, name
    assert accepted("results", results_path,
                    "from iesplan.metrics import PhysicalValidity, summarize_four_dimensions")
    for source in (
        "from iesplan.finance import EvaluationInput, project_npv",
        "from iesplan.finance.triplet import EvaluationInput",
        "from iesplan.finance import *",
        "import iesplan.finance",
    ):
        assert not accepted("tasks", task_path, source), source
    assert not accepted("tasks", _PKG_ROOT / "tasks/service.py",
                        "from iesplan.finance import EvaluationInput")
    for source in (
        "from iesplan.metrics import PhysicalValidity, evaluate_project_investment",
        "from iesplan.metrics.validity import PhysicalValidity",
        "from iesplan.metrics import *",
        "import iesplan.metrics",
    ):
        assert not accepted("results", results_path, source), source
    assert not accepted("results", _PKG_ROOT / "results/other.py",
                        "from iesplan.metrics import ValidityLevel")

def test_domain_source_purity():
    """域源码纯度：无 ORM/跨层导入，无 commit/rollback；contracts 只靠标准库+core。

    顶层混合 models/ 已删除，任何对 iesplan.models.* 的导入（含各域
    persistence.py）一律经 _BANNED_PREFIXES 记违规，不再维护归属表清单；
    表归属事实由门禁 8 从当前目录推导（见 test_architecture_gates）。
    仅允许由精确 importer 从公开门面复用经核对的不可变类型及纯函数。
    """
    violations: list[str] = []
    for domain, path in _iter_domain_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        own_contracts = f"iesplan.{domain}.contracts"
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mod = node.module
                if mod == "__future__":
                    continue
                if path.name == "contracts.py":
                    # contracts 只允许标准库、core 与指定的 finance 公开不可变类型
                    if _is_approved_public_contract_import(domain, path, node):
                        continue
                    if mod.startswith("iesplan.") and not mod.startswith("iesplan.core."):
                        violations.append(f"{domain}/{path.name}:{node.lineno}: {mod}")
                    continue
                else:
                    if mod == own_contracts or mod.startswith("iesplan.core."):
                        continue
                    if mod.split(".")[0] == "sqlalchemy":
                        continue
                if _is_approved_public_contract_import(domain, path, node):
                    continue
                bad = _db_connection_violation(mod, [a.name for a in node.names])
                if bad is not None:
                    violations.append(f"{domain}/{path.name}:{node.lineno}: iesplan.db.{bad}")
                    continue
                for prefix in _BANNED_PREFIXES:
                    if mod == prefix or mod.startswith(prefix + "."):
                        violations.append(f"{domain}/{path.name}:{node.lineno}: {mod}")
                        break
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "iesplan.db":
                        violations.append(
                            f"{domain}/{path.name}:{node.lineno}: import iesplan.db(整模块, 含连接)"
                        )
                        continue
                    for prefix in _BANNED_PREFIXES:
                        if alias.name == prefix or alias.name.startswith(prefix + "."):
                            violations.append(f"{domain}/{path.name}:{node.lineno}: {alias.name}")
                            break
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("commit", "rollback")
            ):
                violations.append(f"{domain}/{path.name}:{node.lineno}: .{node.func.attr}()")
    assert not violations, f"域源码纯度违规: {violations}"
