"""静态架构门禁(宪法 §14.2 原则): 依赖只能指向公开门面, 禁止反向与穿透依赖。

依赖方向: core 不依赖任何业务模块; application 只做跨域编排与事务,
不直引 models/ORM 与裸表; api 只调完整 application 用例, 不直引 ORM、
领域行为, 不持有事务提交; worker/analysis 只消费统一计算结果、回执与
声明输出, 不穿透计算执行, 不驱动引擎; 领域间直接业务依赖禁止,
跨域组合只归 application, 表真相只归领域 persistence。

通用禁止形态: 跨模块私有符号导入与私有属性访问、直接导入 ORM、裸表与
裸 SQL、非所有者持有事务提交、未登记的跨表访问。静态门禁只查依赖事实
(AST import 与调用点), 不锁定私有符号名, 不阻止未来正式实现;
语义行为由行为测试证明。

稳定允许项只有三类(各见对应门禁注释): models.common 共享基元复用、
无状态领域公开纯函数复用、不可变 contract 复用; 其余门禁均为硬强制,
检出即失败。

实现约束: 纯标准库(ast/pathlib)读取源码文本, 绝不 import 业务模块。
"""

from __future__ import annotations

import ast
from pathlib import Path

#: backend/ 目录(本测试文件所在目录的上一级)
_BACKEND_DIR = Path(__file__).resolve().parents[1]
#: 业务包根目录 backend/iesplan/
_PKG_ROOT = _BACKEND_DIR / "iesplan"
#: 各门禁扫描根目录
_CORE_DIR = _PKG_ROOT / "core"
_API_DIR = _PKG_ROOT / "api"
_WORKER_DIR = _PKG_ROOT / "worker"
_APPLICATION_DIR = _PKG_ROOT / "application"

#: 架构门禁中视为"业务模块"的 iesplan 顶层子包(core 一律禁止依赖)。
#: 判定规则见 _is_business_import: 允许根包 iesplan(仅 __version__)与
#: iesplan.core 子树, 其余 iesplan.* 子包(api/storage/worker/
#: analysis/…)均视为业务模块。

# ---------------------------------------------------------------------------
# 门禁 1: core → 业务模块依赖(硬强制)
# ---------------------------------------------------------------------------
# core 不得依赖任何业务模块, 检出即失败。

# ---------------------------------------------------------------------------
# 门禁 2: 跨模块私有符号导入(硬强制)
# ---------------------------------------------------------------------------
# 覆盖形式:
#   - 导入语句: from X import _y / import X._y(imported 名字以下划线开头,
#     排除 __dunder__(如 __version__ 属公开约定));
#   - 属性访问: 已导入模块别名上的私有属性(如 svc._helper)。

# ---------------------------------------------------------------------------
# 门禁 3: api/worker → ORM/连接直接导入(硬强制)
# ---------------------------------------------------------------------------
# 扫描 api/worker 下 iesplan.db 连接符号导入, 检出即失败(另含已删除的
# iesplan.models.* 形态, 保留检查防重现)。合法会话只来自组合根装配的
# session_factory(api 见 iesplan.api.deps, worker 见调用方注入); 直引
# SessionLocal/engine 等一律违规。

#: iesplan.db 中禁止 api/worker 直接导入的连接/ORM 符号。
#: 会话与引擎只归 bootstrap 装配: api 经组合根装配的 session_factory
#: (见 iesplan.api.deps.get_request_db)获取请求会话, worker 经调用方
#: 传入的 session_factory 获取会话; 任何绕开 bootstrap 直取引擎/会话
#: 工厂/会话依赖的行为一律违规。禁止名含已移除的 get_db, 防止以旧名
#: 重建全局请求依赖绕开装配。
_DB_ORM_NAMES = frozenset(
    {"Base", "Session", "SessionLocal", "sessionmaker", "session", "engine", "get_db"}
)


# ---------------------------------------------------------------------------
# 辅助函数(纯 AST, 不 import 业务模块)
# ---------------------------------------------------------------------------


def _module_path(rel: Path) -> str:
    """把相对于业务包根的 .py 相对路径转成模块路径。"""
    parts = list(rel.parts)
    if parts[-1] == "__init__.py":
        parts.pop()
    else:
        parts[-1] = parts[-1][:-3]
    return "iesplan." + ".".join(parts)


def _iter_modules(scan_root: Path, pkg_root: Path = _PKG_ROOT):
    """遍历扫描目录下所有 .py, 产出 (绝对路径, 模块路径)。"""
    for path in sorted(scan_root.rglob("*.py")):
        yield path, _module_path(path.relative_to(pkg_root))


def _is_private(name: str) -> bool:
    """私有符号判定: 下划线开头, 排除 __dunder__(属公开约定, 如 __version__)。"""
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _relative_target(mod: str, node: ast.ImportFrom) -> str:
    """解析 ImportFrom 的目标模块(绝对导入原样; 相对导入按当前模块定位)。

    相对层级: level=1 → 当前包(去掉模块名本身), level=2 → 父包, 依此类推;
    module 为 None(如 from . import x)时只取包基。
    示例: 模块 iesplan.api.config 中 from .auth import x → iesplan.api.auth;
    from ..models import x → iesplan.models。
    """
    if node.level == 0 and node.module:
        return node.module
    parts = mod.split(".")
    base = parts[: len(parts) - node.level] if node.level <= len(parts) else []
    if not base:
        return ""  # 相对层级超出 iesplan 根(不会发生, 但防御)
    if node.module:
        base = base + node.module.split(".")
    return ".".join(base)


def _is_business_import(module: str) -> bool:
    """门禁 1 判定: module 是否为 core 禁止依赖的业务模块。

    允许: 根包 iesplan(仅 __version__)与 iesplan.core 子树;
    其余 iesplan.* 子包(api/storage/worker/analysis/…)均禁止。
    """
    if not module.startswith("iesplan."):
        return False
    return not (module == "iesplan.core" or module.startswith("iesplan.core."))


def _find_core_business_imports(
    scan_root: Path = _CORE_DIR, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, int, str]]:
    """门禁 1: 扫描 core 下所有 import/from, 返回 (模块, 行号, 导入原文)。"""
    found: list[tuple[str, int, str]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if _is_business_import(a.name):
                        found.append((mod, node.lineno, f"import {a.name}"))
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if _is_business_import(node.module):
                    names = ", ".join(a.name for a in node.names)
                    found.append((mod, node.lineno, f"from {node.module} import {names}"))
    return found


def _find_private_symbol_imports(
    scan_root: Path = _PKG_ROOT, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, str]]:
    """门禁 2: 扫描全部 iesplan 模块, 返回 (模块, 符号) 违规清单。

    覆盖三种形式:
      - from X import _y
      - import X._y(点号私有子模块)
      - 模块别名上的私有属性访问(如 config_service._row_to_config)
    """
    found: list[tuple[str, str]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # 收集本模块导入的本地名 -> 完整模块路径(仅 iesplan 内部;
        # 含相对导入 level>0, 如 from ..checker import _x)
        local_to_module: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("iesplan"):
                        local_to_module[a.asname or a.name] = a.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                target = _relative_target(mod, node)
                if target.startswith("iesplan"):
                    for a in node.names:
                        if a.name != "*":
                            local_to_module[a.asname or a.name] = f"{target}.{a.name}"
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("iesplan."):
                        tail = a.name[len("iesplan") + 1 :]
                        if any(_is_private(p) for p in tail.split(".")[1:]):
                            found.append((mod, f"import {a.name}"))
            elif isinstance(node, ast.ImportFrom) and node.module:
                target = _relative_target(mod, node)
                if target.startswith("iesplan"):
                    for a in node.names:
                        if _is_private(a.name):
                            found.append((mod, a.name))
            elif isinstance(node, ast.Attribute) and _is_private(node.attr):
                base = node.value
                if isinstance(base, ast.Name) and base.id in local_to_module:
                    target = local_to_module[base.id]
                    if target.startswith("iesplan.") and not target.startswith(mod):
                        found.append((mod, f"{base.id}.{node.attr}"))
    return found


def _find_api_orm_imports(
    scan_root: Path = _API_DIR, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, int, frozenset[str]]]:
    """门禁 3: 扫描 api/worker 下 iesplan.models.* 与 iesplan.db 连接/ORM 符号导入。

    返回 (模块, 行号, 该行导入的违规符号集合)。覆盖绝对与相对导入
    (如 ``from ..db import SessionLocal`` 经 _relative_target 归一化判定),
    以及 ``import iesplan.db`` 整模块导入(持有模块即持有全部连接符号,
    同属绕开 bootstrap)。合法会话来源只有组合根装配的 session_factory,
    不在扫描豁免之列。
    """
    found: list[tuple[str, int, frozenset[str]]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        by_line: dict[int, set[str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                target = _relative_target(mod, node) if node.level else node.module
                if target == "iesplan.models" or target.startswith("iesplan.models."):
                    by_line.setdefault(node.lineno, set()).update(a.name for a in node.names if a.name != "*")
                elif target == "iesplan.db" or target.startswith("iesplan.db."):
                    bad = {a.name for a in node.names if a.name in _DB_ORM_NAMES}
                    if bad:
                        by_line.setdefault(node.lineno, set()).update(bad)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "iesplan.models" or a.name.startswith("iesplan.models."):
                        by_line.setdefault(node.lineno, set()).add(a.name)
                    elif a.name == "iesplan.db" or a.name.startswith("iesplan.db."):
                        by_line.setdefault(node.lineno, set()).add(a.name)
        found.extend((mod, line, frozenset(names)) for line, names in sorted(by_line.items()))
    return found


# ---------------------------------------------------------------------------
# 门禁测试
# ---------------------------------------------------------------------------


def test_core_no_business_dependencies():
    """架构门禁: 禁止 core 依赖业务模块(宪法 §14.2)。"""
    detected = _find_core_business_imports()
    assert not detected, f"core 依赖业务模块: {detected}"


def test_no_cross_module_private_imports():
    """架构门禁: 禁止跨模块导入私有符号(宪法 §14.2)。"""
    detected = _find_private_symbol_imports()
    assert not detected, f"跨模块私有符号导入: {detected}"


def test_api_no_direct_orm_imports():
    """架构门禁: 禁止 API 直接导入 ORM/连接(会话只来自组合根装配的 session_factory)。"""
    detected = _find_api_orm_imports()
    assert not detected, f"API 直接导入 ORM: {detected}"


def test_worker_no_direct_orm_imports():
    """架构门禁: 禁止 Worker 直接导入 ORM(ORM 查询归 application.worker)。

    硬强制: worker 下出现 iesplan.models.* 或 iesplan.db 连接符号导入即失败。
    """
    detected = _find_api_orm_imports(scan_root=_WORKER_DIR)
    assert not detected, f"Worker 直接导入 ORM(需上收至 application.worker 用例): {detected}"


def test_gate_db_connection_detection(tmp_path):
    """门禁 3 自校验: 绕开 bootstrap 直取连接的形态必须被检出。

    覆盖: from 导入 SessionLocal/engine/get_db、相对导入、整模块导入;
    合法的组合根 session_factory 注入形态不检出。
    """
    pkg = tmp_path / "iesplan"
    api_dir = pkg / "api"
    api_dir.mkdir(parents=True)
    (api_dir / "__init__.py").write_text("")
    (api_dir / "bad_session.py").write_text("from iesplan.db import SessionLocal\n")
    (api_dir / "bad_engine.py").write_text("from iesplan.db import engine\n")
    (api_dir / "bad_getdb.py").write_text("from iesplan.db import get_db\n")
    (api_dir / "bad_module.py").write_text("import iesplan.db\n")
    (api_dir / "bad_relative.py").write_text("from ..db import SessionLocal\n")
    (api_dir / "ok.py").write_text(
        "from iesplan.api.deps import DbSession\n"
        "from sqlalchemy.orm import Session\n"
    )
    detected = _find_api_orm_imports(scan_root=api_dir, pkg_root=pkg)
    mods = {mod for mod, _, _ in detected}
    assert mods == {
        "iesplan.api.bad_session",
        "iesplan.api.bad_engine",
        "iesplan.api.bad_getdb",
        "iesplan.api.bad_module",
        "iesplan.api.bad_relative",
    }, sorted(mods)
    names = {name for _, _, ns in detected for name in ns}
    assert {"SessionLocal", "engine", "get_db", "iesplan.db"} <= names, sorted(names)


# ---------------------------------------------------------------------------
# 门禁 4: api → 事务提交(硬强制)
# ---------------------------------------------------------------------------
# 事务只由 application 提交/回滚(宪法 §5.4); api 下出现 .commit()/.rollback()
# 调用即失败。

# ---------------------------------------------------------------------------
# 门禁 6: worker → services 直接依赖(硬强制)
# ---------------------------------------------------------------------------
# 业务快照读取与跨模块编排归 application.worker; worker 下出现
# iesplan.services.* 导入即失败。

# ---------------------------------------------------------------------------
# 门禁 7: analysis → 计算执行直接依赖(硬强制)
# ---------------------------------------------------------------------------
# analysis 只消费 ComputeResult、ExecutionReceipt 与声明输出; 出现
# engines/services/assembly.plan 导入即失败。

# ---------------------------------------------------------------------------
# 门禁 8: 表归属 + 跨表访问允许项
# ---------------------------------------------------------------------------
# 顶层混合 models/ 已删除, 表真相归各领域 persistence/tables 所有; 所有者
# 集合不再维护代码式表清单, 一律从当前目录事实推导(见 _owner_domains:
# 含 __init__.py 的顶层包目录去掉 _NON_OWNER_DIRS)。历史上的 TABLE_OWNERS
# 手工清单已删除, 不得恢复第二份表清单。

#: 稳定允许项: 跨域表访问必须为零。无业务表的共享列基元(bigint_pk/
#: 正则等)经 iesplan.db 基础设施复用, 不构成跨域业务访问, 故不计入;
#: 允许集保持为空, 任何新增跨域表访问都会使门禁 8 失败。
ALLOWED_SHARED_PRIMITIVE_IMPORTS: set[tuple[str, str]] = set()

#: 门禁 8 扫描范围: 各表所有者域的 persistence.py/tables.py。
#: 非表所有者(application/api/worker/migrations 等)由其他门禁覆盖;
#: db.py 只提供声明基元与建表入口, 不集中注册领域 metadata, 不参评。
_NON_OWNER_DIRS = frozenset(
    {
        "application",
        "api",
        "worker",
        "core",
        "migrations",
        "cli",
        "engines",
        "__pycache__",
    }
)


def _find_api_commit_calls(scan_root: Path = _API_DIR, pkg_root: Path = _PKG_ROOT) -> list[tuple[str, int]]:
    """门禁 4: 扫描 api 下所有 .commit()/.rollback() 调用, 返回 (模块, 行号)。"""
    found: list[tuple[str, int]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("commit", "rollback")
            ):
                found.append((mod, node.lineno))
    return found


def _find_worker_service_imports(
    scan_root: Path = _PKG_ROOT / "worker", pkg_root: Path = _PKG_ROOT
) -> set[tuple[str, str]]:
    """门禁 6: 扫描 worker 下所有 iesplan.services.* 导入, 返回 (模块, 目标) 集合。"""
    found: set[tuple[str, str]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "iesplan.services":
                    found.update((mod, f"iesplan.services.{a.name}") for a in node.names if a.name != "*")
                elif node.module.startswith("iesplan.services."):
                    found.add((mod, node.module))
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "iesplan.services" or a.name.startswith("iesplan.services."):
                        found.add((mod, a.name))
    return found


def _find_analysis_engine_imports(
    scan_root: Path = _PKG_ROOT / "analysis", pkg_root: Path = _PKG_ROOT
) -> set[tuple[str, str]]:
    """门禁 7: 扫描 analysis 下 engines/services/assembly.plan 导入。"""
    found: set[tuple[str, str]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                target = node.module
                if target == "iesplan.engines" or target.startswith("iesplan.engines."):
                    found.add((mod, target))
                elif target == "iesplan.services":
                    found.update((mod, f"iesplan.services.{a.name}") for a in node.names if a.name != "*")
                elif target.startswith("iesplan.services."):
                    found.add((mod, target))
                elif target == "iesplan.assembly.plan" or target.startswith("iesplan.assembly.plan."):
                    found.add((mod, target))
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if (
                        a.name == "iesplan.engines"
                        or a.name.startswith("iesplan.engines.")
                        or a.name == "iesplan.services"
                        or a.name.startswith("iesplan.services.")
                        or a.name == "iesplan.assembly.plan"
                        or a.name.startswith("iesplan.assembly.plan.")
                    ):
                        found.add((mod, a.name))
    return found


def _owner_domains(pkg_root: Path = _PKG_ROOT) -> set[str]:
    """返回表所有者候选域: 含 __init__.py 的顶级包目录, 去掉非所有者。"""
    domains: set[str] = set()
    for child in pkg_root.iterdir():
        if child.is_dir() and (child / "__init__.py").is_file():
            if child.name not in _NON_OWNER_DIRS:
                domains.add(child.name)
    return domains


def _find_cross_model_imports(pkg_root: Path = _PKG_ROOT) -> set[tuple[str, str]]:
    """门禁 8: 扫描各表所有者域的 persistence/tables 对他域同类模块的直接导入,
    返回 (访问方, 目标)。顶层混合 models/ 已删除, 故不再扫描 iesplan.models.*。
    """
    found: set[tuple[str, str]] = set()
    domains = _owner_domains(pkg_root)
    for domain in sorted(domains):
        for fname in ("persistence.py", "tables.py"):
            path = pkg_root / domain / fname
            if not path.is_file():
                continue
            mod = f"iesplan.{domain}.{fname[:-3]}"
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                targets: list[str] = []
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    targets.append(node.module)
                elif isinstance(node, ast.Import):
                    targets.extend(a.name for a in node.names)
                for target in targets:
                    parts = target.split(".")
                    if (
                        len(parts) == 3
                        and parts[0] == "iesplan"
                        and parts[2] in ("persistence", "tables")
                        and parts[1] != domain
                    ):
                        found.add((mod, target))
    return found


def test_api_no_transaction_commit():
    """架构门禁: API 不得提交/回滚事务(宪法 §5.4, 事务只归 application)。"""
    detected = _find_api_commit_calls()
    assert not detected, f"API 层事务提交/回滚(须迁移到 application 用例): {detected}"


def test_worker_no_direct_domain_services():
    """架构门禁: Worker 不得直接依赖 services(业务快照读取与编排归 application.worker)。"""
    detected = _find_worker_service_imports()
    assert not detected, f"Worker 直接依赖 services(须经 application.worker 边界): {sorted(detected)}"


def test_analysis_no_direct_engine_or_services():
    """架构门禁: analysis 不得直接驱动引擎/services/拼装 plan(只消费统一计算结果与声明输出)。"""
    detected = _find_analysis_engine_imports()
    assert not detected, f"analysis 计算执行直接依赖: {sorted(detected)}"


def test_table_ownership_no_new_cross_imports():
    """架构门禁: 跨表 ORM 访问只允许稳定允许项(见 ALLOWED_SHARED_PRIMITIVE_IMPORTS)。"""
    detected = _find_cross_model_imports()
    assert detected == ALLOWED_SHARED_PRIMITIVE_IMPORTS, (
        f"跨表 ORM 访问变化(新增: {sorted(detected - ALLOWED_SHARED_PRIMITIVE_IMPORTS)}, "
        f"缺失: {sorted(ALLOWED_SHARED_PRIMITIVE_IMPORTS - detected)})"
    )


# ---------------------------------------------------------------------------
# 门禁 9–11: application/services 残留、application 裸表/SQL、Worker 事务(硬强制)
# ---------------------------------------------------------------------------
# application 不得导入 iesplan.services, 不得在应用层重声明表/裸 SQL;
# Worker 不得持有 commit/rollback。检出即失败。


def _find_app_service_imports(
    scan_root: Path = _APPLICATION_DIR, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, int, str]]:
    """门禁 9: 扫描 application 下 iesplan.services.* 导入。返回 (模块, 行号, 目标)。"""
    found: list[tuple[str, int, str]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "iesplan.services":
                    found.extend((mod, node.lineno, f"iesplan.services:{a.name}") for a in node.names)
                elif node.module.startswith("iesplan.services."):
                    found.append((mod, node.lineno, node.module))
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "iesplan.services" or a.name.startswith("iesplan.services."):
                        found.append((mod, node.lineno, a.name))
    return sorted(found)


def _find_app_bare_sql(
    scan_root: Path = _APPLICATION_DIR, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, int, str]]:
    """门禁 10: 扫描 application 下 sa.table/Table/text 与 sa insert/update/delete。

    领域 persistence 实现不受该禁止(仅扫描 application/)。返回 (模块, 行号, 形态)。
    """
    found: list[tuple[str, int, str]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "sa"
                and node.func.attr in ("table", "Table", "text", "insert", "update", "delete")
            ):
                found.append((mod, node.lineno, f"sa.{node.func.attr}"))
    return sorted(found)


def _find_worker_transactions(
    scan_root: Path = _WORKER_DIR, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, int, str]]:
    """门禁 11: 扫描 worker 下 .commit()/.rollback() 调用。返回 (模块, 行号, 形态)。"""
    found: list[tuple[str, int, str]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("commit", "rollback")
            ):
                found.append((mod, node.lineno, f".{node.func.attr}()"))
    return sorted(found)


def test_application_no_direct_services():
    """架构门禁 9: application 禁止导入 iesplan.services。"""
    detected = set(_find_app_service_imports())
    assert not detected, f"application→services 直调: {sorted(detected)}"


def test_application_no_bare_sql():
    """架构门禁 10: application 禁止裸表/SQL(表真相只归领域 persistence)。"""
    detected = set(_find_app_bare_sql())
    assert not detected, f"application 裸表/SQL: {sorted(detected)}"


def test_worker_no_transactions():
    """架构门禁 11: Worker 禁止 commit/rollback(事务归 application.worker 用例)。"""
    detected = set(_find_worker_transactions())
    assert not detected, f"Worker 事务调用: {sorted(detected)}"


# ---------------------------------------------------------------------------
# 门禁自校验(构造 AST 断言检测逻辑, 不依赖真实代码状态)
# ---------------------------------------------------------------------------


def _parse_src(src: str) -> ast.Module:
    return ast.parse(src, mode="exec")


def test_gate_private_import_relative_detection():
    """门禁 2 自校验: 相对导入(from ..x import _y)私有符号必须被检出。"""
    # 模拟 iesplan.api.config 中 from ..services import config 私有访问
    tree = _parse_src("from ..services import config\nconfig._row_to_config()\n")
    mod = "iesplan.api.config"
    local_to_module: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            target = _relative_target(mod, node)
            for a in node.names:
                if a.name != "*":
                    local_to_module[a.asname or a.name] = f"{target}.{a.name}"
    assert local_to_module["config"] == "iesplan.services.config"
    # 私有属性访问必须命中
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _is_private(node.attr):
            base = node.value
            if isinstance(base, ast.Name) and base.id in local_to_module:
                hits.append(node.attr)
    assert "_row_to_config" in hits


def test_gate_relative_target_levels():
    """_relative_target 相对层级解析自校验。"""
    cases = {
        "from .auth import x": "iesplan.api.auth",
        "from ..models import x": "iesplan.models",
        "from . import x": "iesplan.api",
        "from iesplan.db import get_db": "iesplan.db",
    }
    for src, expected in cases.items():
        (node,) = [n for n in ast.walk(_parse_src(src)) if isinstance(n, ast.ImportFrom)]
        assert _relative_target("iesplan.api.config", node) == expected


# ---------------------------------------------------------------------------
# 门禁 12–16: 依赖方向门禁(硬强制)
# ---------------------------------------------------------------------------
# 门禁只查依赖事实(AST import), 键为 (模块, 目标域)(同一模块多行合并为一项),
# 不绑定私有文件名与行号。sqlalchemy Session 类型注解属事务管道, 不在 ORM
# 门禁之列; 他域 contracts/contracts2 属不可变 contract 复用, 始终允许。

#: 门禁 12–16 共用的业务域包集合(均有 __init__ 公开门面; core/config/db/models 不在列)。
_BUSINESS_DOMAIN_PACKAGES: frozenset[str] = frozenset(
    {
        "audit",
        "configuration",
        "dataset",
        "devices",
        "engines",
        "finance",
        "identity",
        "metrics",
        "model",
        "modeling",
        "package",
        "planning",
        "project",
        "results",
        "storage",
        "tasks",
    }
)

#: 门禁 15/16 的计算执行包集合(Worker/analysis 禁止穿透)。
_COMPUTE_PACKAGES: frozenset[str] = frozenset({"engines", "metrics", "finance", "analysis", "assembly"})

#: 门禁 16 的 analysis 禁止驱动集合(计算执行包 + services + 任务执行 worker)。
_ANALYSIS_FORBIDDEN_PACKAGES: frozenset[str] = frozenset(
    {"engines", "assembly", "services", "finance", "metrics", "worker"}
)


def _top_pkg_of(target: str) -> str:
    """取 iesplan 导入目标的顶层子包名(如 iesplan.metrics.financial → metrics)。"""
    parts = target.split(".")
    return parts[1] if len(parts) > 1 else ""


def _is_contract_target(target: str) -> bool:
    """不可变 contract 复用判定: 他域 contracts/contracts2 子模块一律允许。"""
    return ".contracts" in target or "contracts2" in target


#: 常设复用豁免: (导入方模块前缀, 公开入口模块全名)。
#: 四维评估规则归 results 域所有, 其状态词汇与 IRR 分类仍以无状态的
#: metrics 公开入口(``iesplan.metrics.__init__``)为唯一权威(公开纯类型/
#: 纯函数复用, 不复制枚举值)。仅豁免 results 域对该公开入口的导入;
#: 目标必须精确等于公开入口, 对 metrics 子文件的直接导入仍属违规。
ALLOWED_STATE_MODEL_REUSE: frozenset[tuple[str, str]] = frozenset(
    {
        ("iesplan.results", "iesplan.metrics"),
    }
)


def _is_exempt_reuse(mod: str, target: str, exempt: frozenset[tuple[str, str]]) -> bool:
    """常设复用豁免判定: 导入方命中豁免条目前缀且目标精确等于公开入口即豁免。

    目标不做前缀匹配: ``iesplan.metrics.validity`` 等子文件穿透不得借
    公开入口条目放行。
    """
    return any(
        (mod == importer or mod.startswith(importer + "."))
        and target == allowed
        for importer, allowed in exempt
    )


def test_public_entry_exemption_is_exact() -> None:
    """公开入口豁免必须精确命中: 根入口放行, 子文件穿透与域外复用仍拒绝。"""
    assert _is_exempt_reuse(
        "iesplan.results.rules", "iesplan.metrics", ALLOWED_STATE_MODEL_REUSE
    )
    assert not _is_exempt_reuse(
        "iesplan.results.rules", "iesplan.metrics.validity", ALLOWED_STATE_MODEL_REUSE
    )
    assert not _is_exempt_reuse(
        "iesplan.results.rules", "iesplan.metrics.financial", ALLOWED_STATE_MODEL_REUSE
    )
    assert not _is_exempt_reuse(
        "iesplan.analysis.foo", "iesplan.metrics", ALLOWED_STATE_MODEL_REUSE
    )


# One approved immutable cross-domain contract: task snapshots reuse the
# value objects owned by finance's public facade. No business functions,
# wildcard imports or implementation modules are exempt.
_FINANCE_CONFIRMATION_VALUES = frozenset({
    "ConstructionPayment", "EvaluationInput", "MaintenanceExpense",
    "MaintenanceUnitCost", "ScaleUnitCostTerm", "CostComponentShareTerm",
})


def _is_task_finance_value_import(mod: str, node: ast.AST) -> bool:
    return (
        mod == "iesplan.tasks.contracts"
        and isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == "iesplan.finance"
        and bool(node.names)
        and all(alias.name in _FINANCE_CONFIRMATION_VALUES for alias in node.names)
    )


def _iter_domain_imports(
    scan_root: Path,
    forbidden: frozenset[str],
    own_top: str | None = None,
    pkg_root: Path = _PKG_ROOT,
    exempt: frozenset[tuple[str, str]] = frozenset(),
) -> set[tuple[str, str]]:
    """通用依赖事实扫描: 返回 (模块, 目标顶层包) 集合。

    覆盖三种绝对导入形态: import iesplan.X[.Y]、from iesplan[.X…] import …、
    from iesplan import X(含根包直引领域形态, 如 project/access 经根包调用 identity)。
    contract 目标与包外目标自动排除; own_top 指定时排除自身域;
    exempt 命中(ALLOWED_STATE_MODEL_REUSE)时排除常设复用。
    """
    found: set[tuple[str, str]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if own_top == "tasks" and _is_task_finance_value_import(mod, node):
                continue
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "iesplan":
                    targets.extend(f"iesplan.{a.name}" for a in node.names if a.name != "*")
                else:
                    targets.append(node.module)
            for target in targets:
                if not target.startswith("iesplan."):
                    continue
                if _is_contract_target(target):
                    continue
                if _is_exempt_reuse(mod, target, exempt):
                    continue
                top = _top_pkg_of(target)
                if top not in forbidden:
                    continue
                if own_top is not None and top == own_top:
                    continue
                found.add((mod, top))
    return found


def _find_application_orm_imports(
    scan_root: Path = _APPLICATION_DIR, pkg_root: Path = _PKG_ROOT
) -> set[tuple[str, str]]:
    """门禁 12: 扫描 application 下 iesplan.models.* 与 iesplan.db 导入。

    返回 (模块, 目标) 集合, 目标为 models 子模块名或 db。sqlalchemy 类型注解
    不在扫描范围(事务管道, 非 ORM 表依赖)。
    """
    found: set[tuple[str, str]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "iesplan.models" or node.module.startswith("iesplan.models."):
                    found.add((mod, node.module.split(".")[2] if "." in node.module[8:] else "models"))
                elif node.module == "iesplan.db" or node.module.startswith("iesplan.db."):
                    found.add((mod, "db"))
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "iesplan.models" or a.name.startswith("iesplan.models."):
                        found.add((mod, a.name.split(".")[2] if a.name.count(".") > 1 else "models"))
                    elif a.name == "iesplan.db" or a.name.startswith("iesplan.db."):
                        found.add((mod, "db"))
    return found


def test_application_no_models_orm():
    """架构门禁 12: application 禁止直引 iesplan.models/ORM(表真相只归领域 persistence)。"""
    detected = _find_application_orm_imports()
    assert not detected, f"application→models/ORM 穿透: {sorted(detected)}"


def test_api_no_direct_domain_behavior():
    """架构门禁 13: API 禁止直接调用领域行为组织业务(只调完整 application 用例)。

    领域 *.contracts DTO 复用允许; 其余领域根包/行为子模块导入即违规。
    """
    detected = _iter_domain_imports(_API_DIR, _BUSINESS_DOMAIN_PACKAGES)
    assert not detected, f"API→领域行为直调: {sorted(detected)}"


def _find_cross_domain_behavior_imports(pkg_root: Path = _PKG_ROOT) -> set[tuple[str, str]]:
    """门禁 14: 扫描各业务域对他域行为的直接依赖。返回 (模块, 他域) 集合。

    领域间不得直接组合业务: 他域根包/行为子模块导入即违规; 他域 contracts
    属不可变 contract 复用, 允许; ALLOWED_STATE_MODEL_REUSE 属常设复用, 允许。
    跨领域授权与工作流归 application。
    """
    found: set[tuple[str, str]] = set()
    for domain in sorted(_BUSINESS_DOMAIN_PACKAGES):
        scan_root = pkg_root / domain
        if not scan_root.is_dir():
            continue
        found |= _iter_domain_imports(
            scan_root, _BUSINESS_DOMAIN_PACKAGES, own_top=domain, exempt=ALLOWED_STATE_MODEL_REUSE
        )
    return found


def test_no_forbidden_cross_domain_deps():
    """架构门禁 14: 禁止领域间直接业务依赖(跨域组合只归 application)。"""
    detected = _find_cross_domain_behavior_imports()
    assert not detected, f"领域间直接业务依赖: {sorted(detected)}"

def test_tasks_finance_confirmation_exemption_is_exact(tmp_path: Path) -> None:
    """Allow only the public immutable values, never finance behavior."""
    pkg_root = tmp_path / "iesplan"
    task_root = pkg_root / "tasks"
    task_root.mkdir(parents=True)
    contract = task_root / "contracts.py"

    def forbidden_imports() -> set[tuple[str, str]]:
        return _iter_domain_imports(
            task_root, _BUSINESS_DOMAIN_PACKAGES, own_top="tasks",
            pkg_root=pkg_root, exempt=ALLOWED_STATE_MODEL_REUSE,
        )

    contract.write_text(
        "from iesplan.finance import ConstructionPayment, EvaluationInput, MaintenanceExpense, "
        "MaintenanceUnitCost, ScaleUnitCostTerm, CostComponentShareTerm\n",
        encoding="utf-8",
    )
    assert forbidden_imports() == set()
    for bad in (
        "from iesplan.finance import EvaluationInput, project_npv\n",
        "from iesplan.finance import evaluate_project_investment\n",
        "from iesplan.finance.triplet import evaluate_project_investment\n",
        "from iesplan.finance import *\n",
        "import iesplan.finance\n",
    ):
        contract.write_text(bad, encoding="utf-8")
        assert forbidden_imports() == {("iesplan.tasks.contracts", "finance")}, bad
    contract.write_text("from iesplan.finance import EvaluationInput\n", encoding="utf-8")
    (task_root / "other.py").write_text(
        "from iesplan.finance import EvaluationInput\n", encoding="utf-8",
    )
    assert forbidden_imports() == {("iesplan.tasks.other", "finance")}



def test_worker_no_compute_penetration():
    """架构门禁 15: Worker 禁止计算穿透(不拼 solver 命令、不解释装配、不承担结果分析)。

    Worker 只保留任务领取、租约、调用 application.worker 与隔离执行壳。
    """
    detected = _iter_domain_imports(_WORKER_DIR, _COMPUTE_PACKAGES)
    assert not detected, f"Worker 计算穿透: {sorted(detected)}"


def test_analysis_no_engine_driving():
    """架构门禁 16: analysis 禁止驱动 engine(不构造 plan、不调用引擎, 只消费统一计算结果)。

    门禁 7 已覆盖 engines/services/assembly.plan 直接导入; 本门禁覆盖
    finance/metrics/worker 等计算执行穿透。
    """
    detected = _iter_domain_imports(_PKG_ROOT / "analysis", _ANALYSIS_FORBIDDEN_PACKAGES)
    assert not detected, f"analysis 驱动 engine: {sorted(detected)}"


def test_stable_allowed_items_still_present():
    """架构门禁 17: 稳定允许项必须仍被对应扫描器命中(消失即失败)。"""
    detected = _find_cross_model_imports()
    assert ALLOWED_SHARED_PRIMITIVE_IMPORTS <= detected, (
        f"稳定允许项已消失(须同步更新 ALLOWED_SHARED_PRIMITIVE_IMPORTS): "
        f"{sorted(ALLOWED_SHARED_PRIMITIVE_IMPORTS - detected)}"
    )


def _is_application_impl_module_import(
    target: str, imported_name: str, *, pkg_root: Path = _PKG_ROOT
) -> bool:
    """Return whether an imported name resolves to an application implementation module.

    ``from iesplan.application.<family> import <name>`` has a three-segment
    import target, so checking only the target depth misses module objects such
    as ``maintenance`` or ``views``.  Resolve only names backed by a real
    ``.py`` module or package directory; ordinary public functions with the
    same import shape remain allowed.
    """
    parts = target.split(".")
    if len(parts) != 3 or parts[:2] != ["iesplan", "application"]:
        return False
    family_dir = pkg_root / "application" / parts[2]
    return (family_dir / f"{imported_name}.py").is_file() or (
        family_dir / imported_name / "__init__.py"
    ).is_file()


def _find_application_impl_imports() -> set[tuple[str, str]]:
    """扫描 api/worker 对 application 子包实现文件的直接导入。

    只允许 ``iesplan.application`` 根与 ``iesplan.application.<族>``
    用例族公开门面(深度 ≤ 3); ``iesplan.application.<族>.<实现文件>``
    (深度 > 3)一律记录, 不设例外表。
    """
    found: set[tuple[str, str]] = set()
    for scan_root in (_API_DIR, _WORKER_DIR):
        for path, mod in _iter_modules(scan_root, _PKG_ROOT):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                targets: list[str] = []
                if isinstance(node, ast.Import):
                    targets.extend(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    # Keep the imported names so a three-segment family import
                    # can distinguish a module object from a public symbol.
                    if node.module.startswith("iesplan.application."):
                        for alias in node.names:
                            if _is_application_impl_module_import(node.module, alias.name):
                                found.add((mod, f"{node.module}.{alias.name}"))
                    targets.append(node.module)
                for target in targets:
                    parts = target.split(".")
                    if len(parts) > 3 and parts[:2] == ["iesplan", "application"]:
                        found.add((mod, target))
    return found


def test_api_worker_use_application_public_facades():
    """架构门禁: api/worker 只经 application 用例族公开门面, 不穿透实现文件。

    跨模块只调用 ``iesplan.application.<族>`` 门面; 实现文件
    (auth_cases/views/maintenance/quotas/endpoint_cases/lifecycle/…)只由
    各族 __init__ 选择性重导出。本门禁只查依赖形态(模块深度), 不锁定
    函数名、行号, 不设白名单/债务表。
    """
    detected = _find_application_impl_imports()
    assert not detected, f"api/worker 穿透 application 实现文件: {sorted(detected)}"


def test_application_gate_detects_family_module_object_import():
    """三段式族导入中的实现模块对象必须被门禁识别。"""
    assert _is_application_impl_module_import("iesplan.application.tasks", "maintenance")
    assert not _is_application_impl_module_import("iesplan.application.tasks", "enqueue_task")


# ---------------------------------------------------------------------------
# 门禁 18: application 用例族之间禁止穿透他族实现文件(硬强制)
# ---------------------------------------------------------------------------
# 各 application 子包(用例族)之间只经对方 ``iesplan.application.<族>``
# 公开门面组合; 直接导入他族实现文件即失败。覆盖两种形态:
#   - ``iesplan.application.<他族>.<实现...>``(深度 > 3, 含 import 与 from);
#   - 三段式族导入中的实现模块对象
#     (``from iesplan.application.<他族> import <实现模块>``, 以文件系统判定,
#     复用 _is_application_impl_module_import)。
# 允许: 同族内部导入、族公开门面导入(``iesplan.application.<族>``)、
# application 根直属模块(族外共享核, 如 namespace)不参评。
# 本门禁只查依赖形态(导入方模块, 目标实现), 不锁定函数名/行号, 不设白名单。


def _application_family_of(path: Path, scan_root: Path = _APPLICATION_DIR) -> str | None:
    """取 application 下源码文件所属用例族名(首级子包目录名)。

    仅首级为包目录(含 __init__.py)时返回族名; application 根直属模块
    返回 None(不参评)。
    """
    try:
        rel = path.relative_to(scan_root)
    except ValueError:
        return None
    if len(rel.parts) < 2:
        return None
    family_dir = scan_root / rel.parts[0]
    if family_dir.is_dir() and (family_dir / "__init__.py").is_file():
        return rel.parts[0]
    return None


def _find_cross_application_family_impl_imports(
    scan_root: Path = _APPLICATION_DIR, pkg_root: Path = _PKG_ROOT
) -> set[tuple[str, str]]:
    """门禁 18: 扫描 application 各子包对他族实现文件的直接导入。

    返回 (模块, 目标实现) 集合, 同一模块多行合并为一项。
    """
    found: set[tuple[str, str]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        family = _application_family_of(path, scan_root)
        if family is None:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    parts = a.name.split(".")
                    if len(parts) > 3 and parts[:2] == ["iesplan", "application"]:
                        if parts[2] != family:
                            found.add((mod, a.name))
            elif isinstance(node, ast.ImportFrom) and (node.module or node.level):
                target = _relative_target(mod, node)
                if not target.startswith("iesplan.application."):
                    continue
                parts = target.split(".")
                if len(parts) == 3:
                    # 族门面导入: 仅实现模块对象属穿透, 公开符号允许。
                    for a in node.names:
                        if a.name == "*":
                            continue
                        if _is_application_impl_module_import(
                            target, a.name, pkg_root=pkg_root
                        ) and parts[2] != family:
                            found.add((mod, f"{target}.{a.name}"))
                elif len(parts) > 3 and parts[2] != family:
                    found.add((mod, target))
    return found


def test_application_no_cross_family_impl_imports():
    """架构门禁 18: application 用例族之间禁止穿透他族实现文件(只经对方族公开门面组合)。"""
    detected = _find_cross_application_family_impl_imports()
    assert not detected, f"application 用例族实现文件穿透: {sorted(detected)}"


# ---------------------------------------------------------------------------
# 门禁 19–20: 稳定依赖规则收敛(硬强制)
# ---------------------------------------------------------------------------
# - 门禁 19: 顶层混合 models/ 与 engines/ 包不得存在(表真相归各领域
#   persistence/tables 所有; 计算边界归 computation)。
#   只查顶层包目录存在形态, 不锁文件清单。
# - 门禁 20: Worker 不得导入 computation（计算能力在 0.8 由组合根接入）。
#   只查 worker → computation 导入形态, 不锁函数名/行号, 不设白名单。
# - 门禁 18(跨 application 实现穿透)已存在, 本轮仅验证其通过, 不新增。


def _find_removed_top_packages(pkg_root: Path = _PKG_ROOT) -> list[str]:
    """门禁 19: 检查已删除的顶层包(models/engines)是否重现。返回存在的包名。"""
    return [name for name in ("models", "engines") if (pkg_root / name).exists()]


def _find_worker_computation_imports(
    scan_root: Path = _WORKER_DIR, pkg_root: Path = _PKG_ROOT
) -> set[tuple[str, str]]:
    """门禁 20: 扫描 worker 下所有 iesplan.computation 导入。返回 (模块, 目标) 集合。"""
    found: set[tuple[str, str]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "iesplan":
                    targets.extend(f"iesplan.{a.name}" for a in node.names if a.name != "*")
                else:
                    targets.append(node.module)
            for target in targets:
                if target == "iesplan.computation" or target.startswith("iesplan.computation."):
                    found.add((mod, target))
    return found


def test_no_mixed_models_or_engines_packages():
    """架构门禁 19: 顶层混合 models/ 与 engines/ 包不得重现。"""
    detected = _find_removed_top_packages()
    assert not detected, f"已删除顶层包重现(表真相归领域/computation): {detected}"


def test_worker_no_computation_business():
    """架构门禁 20：Worker 不得直接导入 computation。"""
    detected = _find_worker_computation_imports()
    assert not detected, f"Worker 直接导入 computation: {sorted(detected)}"


def test_gate_removed_packages_detection(tmp_path):
    """门禁 19 自校验: 重现的顶层包必须被检出, 不存在时为零。"""
    assert _find_removed_top_packages(pkg_root=tmp_path) == []
    (tmp_path / "engines").mkdir()
    assert _find_removed_top_packages(pkg_root=tmp_path) == ["engines"]


def test_gate_worker_computation_detection(tmp_path):
    """门禁 20 自校验: worker 对 computation 的导入必须被检出。"""
    worker_dir = tmp_path / "iesplan" / "worker"
    worker_dir.mkdir(parents=True)
    (worker_dir / "__init__.py").write_text("")
    (worker_dir / "bad.py").write_text("from iesplan.computation import registry\n")
    detected = _find_worker_computation_imports(
        scan_root=worker_dir, pkg_root=tmp_path / "iesplan"
    )
    assert detected == {("iesplan.worker.bad", "iesplan.computation")}


# ---------------------------------------------------------------------------
# 门禁 21: bootstrap 不得直引 persistence 与动态导入(硬强制)
# ---------------------------------------------------------------------------
# 领域表/触发器的唯一真相归拥有者领域 persistence 所有, 公开出口只归各领域
# 公开门面 IMMUTABLE_TABLES; 组合根只做显式
# 编排调用。bootstrap 下出现 *.persistence 导入(绝对/相对/整模块)或
# importlib.import_module/__import__ 字符串加载即失败。
# 本门禁只查依赖形态(模块路径含 persistence 段、动态加载调用), 不维护固定
# 文件清单与白名单, 不锁定函数名与行号。

#: bootstrap 扫描根目录(组合根包)。
_BOOTSTRAP_DIR = _PKG_ROOT / "bootstrap"


def _has_persistence_segment(module: str) -> bool:
    """persistence 段判定: 点号路径中含恰好为 persistence 的段。"""
    return "persistence" in module.split(".")


def _find_bootstrap_persistence_imports(
    scan_root: Path = _BOOTSTRAP_DIR, pkg_root: Path = _PKG_ROOT
) -> set[tuple[str, str]]:
    """门禁 21a: 扫描 bootstrap 下模块路径含 persistence 段的导入。

    覆盖绝对与相对导入(相对经 _relative_target 归一化判定)以及整模块导入
    (如 import iesplan.audit.persistence); 返回 (模块, 目标) 集合。
    """
    found: set[tuple[str, str]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or node.level):
                target = _relative_target(mod, node)
                if target.startswith("iesplan") and _has_persistence_segment(target):
                    found.add((mod, target))
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("iesplan") and _has_persistence_segment(a.name):
                        found.add((mod, a.name))
    return found


def _find_bootstrap_dynamic_imports(
    scan_root: Path = _BOOTSTRAP_DIR, pkg_root: Path = _PKG_ROOT
) -> set[tuple[str, int]]:
    """门禁 21b: 扫描 bootstrap 下字符串动态加载调用。

    覆盖 importlib.import_module(...)、from importlib import import_module 后的
    import_module(...) 直调与 __import__(...) 调用形态; 返回 (模块, 行号) 集合。
    """
    found: set[tuple[str, int]] = set()
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "import_module":
                found.add((mod, node.lineno))
            elif isinstance(func, ast.Name) and func.id in ("import_module", "__import__"):
                found.add((mod, node.lineno))
    return found


def test_bootstrap_no_persistence_or_dynamic_imports():
    """架构门禁 21: bootstrap 只经领域公开门面编排, 不得直引 persistence 与动态导入。"""
    persistence_hits = _find_bootstrap_persistence_imports()
    assert not persistence_hits, f"bootstrap 直引 persistence(须经领域公开门面): {sorted(persistence_hits)}"
    dynamic_hits = _find_bootstrap_dynamic_imports()
    assert not dynamic_hits, f"bootstrap 动态导入(须静态导入领域公开门面): {sorted(dynamic_hits)}"


def test_gate_bootstrap_import_detection(tmp_path):
    """门禁 21 自校验: persistence 段导入与字符串动态加载必须被检出, 门面编排不检出。

    样例全部写 tmp_path, 不落地正式源码。
    """
    pkg = tmp_path / "iesplan"
    boot = pkg / "bootstrap"
    boot.mkdir(parents=True)
    (boot / "__init__.py").write_text("from iesplan.audit import IMMUTABLE_TABLES\n")
    (boot / "bad_direct.py").write_text("from iesplan.audit.persistence import install_tables\n")
    (boot / "bad_module.py").write_text("import iesplan.tasks.persistence\n")
    (boot / "bad_relative.py").write_text("from ..audit.persistence import IMMUTABLE_TABLES\n")
    (boot / "bad_importlib.py").write_text(
        "import importlib\nimportlib.import_module('iesplan.audit.persistence')\n"
    )
    (boot / "bad_dunder.py").write_text("__import__('iesplan.audit.persistence')\n")
    persistence_hits = _find_bootstrap_persistence_imports(scan_root=boot, pkg_root=pkg)
    assert {mod for mod, _ in persistence_hits} == {
        "iesplan.bootstrap.bad_direct",
        "iesplan.bootstrap.bad_module",
        "iesplan.bootstrap.bad_relative",
    }, sorted(persistence_hits)
    dynamic_hits = _find_bootstrap_dynamic_imports(scan_root=boot, pkg_root=pkg)
    assert {mod for mod, _ in dynamic_hits} == {
        "iesplan.bootstrap.bad_importlib",
        "iesplan.bootstrap.bad_dunder",
    }, sorted(dynamic_hits)


# ---------------------------------------------------------------------------
# 门禁 22–25: 1.1.5 五容器架构与运行时模块化门禁 (S3 Part 2)
# ---------------------------------------------------------------------------


def _find_docker_imports(
    scan_root: Path = _PKG_ROOT, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, int, str]]:
    """门禁 22: 扫描 backend/iesplan 下所有 import docker / from docker.*。"""
    found: list[tuple[str, int, str]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "docker" or a.name.startswith("docker."):
                        found.append((mod, node.lineno, f"import {a.name}"))
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "docker" or node.module.startswith("docker."):
                    found.append((mod, node.lineno, f"from {node.module}"))
    return found


def _find_api_job_runner_or_worker_imports(
    scan_root: Path = _API_DIR, pkg_root: Path = _PKG_ROOT
) -> list[tuple[str, int, str]]:
    """门禁 23: HTTP API 路由不得直接导入 worker、job_runner_client 或 stage_runner。"""
    forbidden_substrings = ("job_runner_client", "stage_runner")
    found: list[tuple[str, int, str]] = []
    for path, mod in _iter_modules(scan_root, pkg_root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                targets.append(node.module)
                if node.module == "iesplan.computation" or node.module == "iesplan.computation.runtime":
                    for a in node.names:
                        if any(tok in a.name.lower() for tok in ("jobrunner", "stagerunner")):
                            found.append((mod, node.lineno, f"{node.module}.{a.name}"))
            for target in targets:
                if target == "iesplan.worker" or target.startswith("iesplan.worker."):
                    found.append((mod, node.lineno, target))
                elif any(tok in target for tok in forbidden_substrings):
                    found.append((mod, node.lineno, target))
    return found


def _find_repo_root() -> Path | None:
    """Locate repository root (direct checkout or mounted /repo inside test container)."""
    import os

    env_root = os.environ.get("PIES_REPO_ROOT")
    candidates = [Path(env_root)] if env_root else []
    candidates.extend([Path(__file__).resolve().parents[2], Path("/repo")])
    for candidate in candidates:
        if (candidate / "docker-compose.yml").is_file() and (candidate / "contracts" / "schemas").is_dir():
            return candidate
    return None


def _parse_compose_services(compose_text: str) -> dict[str, dict[str, object]]:
    """Minimal stdlib parser for top-level services, scalar fields, volumes, environment, and profiles."""
    services: dict[str, dict[str, object]] = {}
    in_services = False
    current_service: str | None = None
    current_section: str | None = None
    for raw_line in compose_text.splitlines():
        stripped = raw_line.split("#", 1)[0].rstrip()
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        text = stripped.strip()
        if indent == 0:
            in_services = text == "services:"
            current_service = None
            current_section = None
            continue
        if not in_services:
            continue
        if indent == 2 and text.endswith(":"):
            current_service = text[:-1].strip()
            services[current_service] = {"volumes": [], "environment": {}, "profiles": []}
            current_section = None
            continue
        if current_service is None:
            continue
        if indent == 4 and text.endswith(":"):
            current_section = text[:-1].strip()
            continue
        if indent == 4:
            current_section = None
            if ":" in text:
                k, v = text.split(":", 1)
                services[current_service][k.strip()] = v.strip().strip("\"'")
            continue
        if indent >= 6 and current_section == "volumes" and text.startswith("- "):
            item = text[2:].strip().strip("\"'")
            services[current_service]["volumes"].append(item)  # type: ignore[union-attr]
        elif indent >= 6 and current_section == "profiles" and text.startswith("- "):
            item = text[2:].strip().strip("\"'")
            services[current_service]["profiles"].append(item)  # type: ignore[union-attr]
        elif indent >= 6 and current_section == "environment" and ":" in text:
            k, v = text.split(":", 1)
            services[current_service]["environment"][k.strip()] = v.strip().strip("\"'")  # type: ignore[index]
    return services


def _assert_compose_topology(services: dict[str, dict[str, object]]) -> None:
    assert "io_worker" not in services
    assert "compute_worker" not in services
    assert "builtin_stages" not in services, "1.3.0 已退役 builtin_stages 一次性镜像服务"
    persistent = {
        name
        for name, cfg in services.items()
        if not cfg["profiles"] and cfg.get("restart") != "no"  # type: ignore[truthy-bool]
    }
    assert persistent == {"postgres", "redis", "job_runner", "backend", "web"}
    if "plugin_base" in services:
        assert services["plugin_base"].get("restart") == "no"
        assert services["plugin_base"].get("image") == "pies-plugin-base:latest"
    assert "e2e" in services and services["e2e"]["profiles"] == ["e2e"]

    sock_services = [
        name
        for name, cfg in services.items()
        if any("/var/run/docker.sock" in vol for vol in cfg["volumes"])  # type: ignore[attr-defined]
    ]
    assert sock_services == ["job_runner"], f"docker.sock 只能挂载于 job_runner, 实际: {sock_services}"

    backend_env = services["backend"]["environment"]  # type: ignore[index]
    assert backend_env.get("IESPLAN_JOB_RUNNER_URL") == "http://job_runner:8090"
    assert backend_env.get("IESPLAN_STAGE_ROOT") == "/data/stages"
    assert backend_env.get("IESPLAN_EMBEDDED_SCHEDULER") == "true"
    assert "./data:/data" in services["backend"]["volumes"]  # type: ignore[operator]
    assert "./data:/data" in services["job_runner"]["volumes"]  # type: ignore[operator]


def test_backend_no_docker_imports() -> None:
    """架构门禁 22: backend/iesplan 禁止导入 docker SDK。"""
    detected = _find_docker_imports()
    assert not detected, f"backend/iesplan 禁止导入 docker: {detected}"


def test_api_no_job_runner_or_worker_imports() -> None:
    """架构门禁 23: API 路由禁止直接导入 job_runner_client/stage_runner/worker。"""
    detected = _find_api_job_runner_or_worker_imports()
    assert not detected, f"API 路由越权导入调度/容器执行器: {detected}"


def test_compose_five_container_topology_and_docker_sock_isolation() -> None:
    """架构门禁 24: docker-compose.yml 仅含 5 个常驻服务及一次性构建服务，docker.sock 仅挂 job_runner。"""
    import pytest

    repo_root = _find_repo_root()
    if repo_root is None:
        pytest.skip("docker-compose.yml not mounted in backend-only container context")
    compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    services = _parse_compose_services(compose_text)
    _assert_compose_topology(services)


def test_compose_topology_gate_allows_oneshot_plugin_base_and_forbids_builtin_stages() -> None:
    """门禁 24 自校验: 仅允许 restart='no' 的 plugin_base，禁止 builtin_stages 或第 6 个常驻服务。"""
    import pytest

    valid = """\
services:
  postgres:
    image: postgres:16-alpine
    restart: unless-stopped
  redis:
    image: redis:7-alpine
    restart: unless-stopped
  plugin_base:
    image: pies-plugin-base:latest
    command: ["python", "-c", "pass"]
    restart: "no"
  job_runner:
    build: ./job_runner
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./data:/data
    restart: unless-stopped
  backend:
    build:
      context: .
      dockerfile: backend/Dockerfile
    environment:
      IESPLAN_JOB_RUNNER_URL: http://job_runner:8090
      IESPLAN_STAGE_ROOT: /data/stages
      IESPLAN_EMBEDDED_SCHEDULER: "true"
    volumes:
      - ./data:/data
    restart: unless-stopped
  web:
    build: ./frontend
    restart: unless-stopped
  e2e:
    build: ./frontend
    profiles:
      - e2e
"""
    _assert_compose_topology(_parse_compose_services(valid))

    persistent_base = valid.replace('restart: "no"', "restart: unless-stopped")
    with pytest.raises(AssertionError):
        _assert_compose_topology(_parse_compose_services(persistent_base))

    with_builtin = valid.replace("plugin_base:", "builtin_stages:").replace(
        "pies-plugin-base:latest", "pies-builtin-stages:1.2.0"
    )
    with pytest.raises(AssertionError):
        _assert_compose_topology(_parse_compose_services(with_builtin))

    sock_base = valid.replace(
        '    restart: "no"',
        '    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock\n    restart: "no"',
    )
    with pytest.raises(AssertionError):
        _assert_compose_topology(_parse_compose_services(sock_base))


def test_sdk_retired_and_zero_sdk_imports() -> None:
    """架构门禁 25 (1.3.0): sdk/ 已彻底退役，全仓零 pies_sdk 导入。"""
    import pytest

    repo_root = _find_repo_root()
    if repo_root is None:
        pytest.skip("repo root not mounted in backend-only container context")
    assert not (repo_root / "sdk").exists(), "sdk/ 目录应已彻底退役删除"

    hits: list[tuple[str, int, str]] = []
    for sub in ("backend", "job_runner", "market", "market_gateway"):
        sub_dir = repo_root / sub
        if not sub_dir.is_dir():
            continue
        for py_file in sorted(sub_dir.rglob("*.py")):
            rel = py_file.relative_to(repo_root).as_posix()
            if rel.startswith(("backend/tests/", "market/tests/")):
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name.split(".")[0] == "pies_sdk":
                            hits.append((rel, node.lineno, f"import {a.name}"))
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module.split(".")[0] == "pies_sdk":
                        hits.append((rel, node.lineno, f"from {node.module}"))
    assert not hits, f"全仓禁止残留 pies_sdk 导入: {hits}"


def test_legacy_standalone_worker_daemon_retired() -> None:
    """架构门禁 26 (ADR-0016 S4): 独立常驻 Worker 进程入口与旧装配函数已退场。"""
    assert not (_WORKER_DIR / "main.py").exists(), (
        "独立常驻 Worker 入口 backend/iesplan/worker/main.py 应已退场"
    )
    bootstrap_init = (_PKG_ROOT / "bootstrap" / "__init__.py").read_text(encoding="utf-8")
    tree = ast.parse(bootstrap_init)
    defined_funcs = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    retired = {"assemble_compute_worker", "assemble_io_worker", "assemble_task_runtime"}
    leaked = sorted(retired & defined_funcs)
    assert not leaked, f"bootstrap 中仍残留已退场的旧 Worker 装配函数: {leaked}"


def test_single_source_schemas_in_contracts() -> None:
    """架构门禁 27 (1.3.0): 全部公开 JSON Schema 单源收口于 contracts/schemas/，无重复副本。"""
    import pytest

    repo_root = _find_repo_root()
    if repo_root is None:
        pytest.skip("repo root not mounted in backend-only container context")
    contracts_dir = repo_root / "contracts" / "schemas"
    assert contracts_dir.is_dir()
    assert (contracts_dir / "device-model-1.0.0.schema.json").is_file()
    assert (contracts_dir / "plugin-1.0.0.schema.json").is_file()
    contract_names = {p.name for p in contracts_dir.glob("*.schema.json")}
    assert not [
        p for p in (repo_root / "backend" / "iesplan").rglob("*.schema.json")
        if p.name in contract_names
    ]
    assert not list((repo_root / "market").rglob("*.schema.json"))


def test_builtin_stage_privileges_and_embedded_solver_retired() -> None:
    """架构门禁 28 (1.3.0 Slice 2): 彻底退役内置阶段特权、内嵌 MILP/HiGHS 与根部 plugins/。"""
    assert not (_BACKEND_DIR / "solver-executables").exists(), (
        "backend/solver-executables 应已迁入 market/artifacts/ies/ies.solver.highs"
    )
    assert not (_PKG_ROOT / "finance" / "forward.py").exists(), (
        "backend/iesplan/finance/forward.py 应已迁入 market/artifacts/ies/ies.evaluator.finance"
    )
    gen_files = sorted(
        p.name for p in (_PKG_ROOT / "computation" / "generators").glob("*.py")
    )
    assert gen_files == ["__init__.py", "descriptor.py", "registry.py"], (
        f"backend/iesplan/computation/generators 仅允许保留协议与注册表，发现残留: {gen_files}"
    )

    forbidden_imports = frozenset({"highspy", "pies_sdk", "pies_market"})
    forbidden_tokens = (
        "BuiltinStageCatalog",
        "BUILTIN_GENERATOR_HIGHS_MILP_SPEC",
        "BUILTIN_SOLVER_HIGHS_SPEC",
        "BUILTIN_EVALUATOR_FINANCE_SPEC",
        "BUILTIN_PREDICTOR_NAIVE_SPEC",
        "pies-builtin-stages",
    )
    import_hits: list[tuple[str, int, str]] = []
    token_hits: list[tuple[str, str]] = []
    for py_file in sorted(_PKG_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_PKG_ROOT).as_posix()
        text = py_file.read_text(encoding="utf-8")
        for tok in forbidden_tokens:
            if tok in text:
                token_hits.append((rel, tok))
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.split(".")[0] in forbidden_imports:
                        import_hits.append((rel, node.lineno, a.name))
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module.split(".")[0] in forbidden_imports:
                    import_hits.append((rel, node.lineno, node.module))

    assert not import_hits, f"backend/iesplan 禁止导入求解器/插件包: {import_hits}"
    assert not token_hits, f"backend/iesplan 仍残留已退役内置特权引用: {token_hits}"

    repo_root = _find_repo_root()
    if repo_root is not None:
        assert not (repo_root / "plugins").exists(), (
            "仓库根目录 plugins/ 应已彻底删除，官方核心插件统一归口 market/artifacts/ies/"
        )
        shared_dir = repo_root / "market" / "official_shared" / "ies_official_compute"
        if shared_dir.is_dir():
            shared_files = sorted(p.name for p in shared_dir.glob("*.py"))
            assert shared_files == ["__init__.py", "finance_rules.py", "metrics.py"], (
                "market/official_shared/ies_official_compute 仅允许保留纯数学规则，"
                f"发现多余文件: {shared_files}"
            )
