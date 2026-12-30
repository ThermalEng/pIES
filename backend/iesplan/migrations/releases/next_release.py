"""待发布版本段（滚动累加槽，与下一版本号解耦）。

本文件承载「上一公开正式版（当前为 v2.1.0）之后、下一公开正式版尚未打 Tag 前」
所有累积的数据库结构与可编辑草稿迁移步骤。

发版冻结流程（确定最终版本号 ``X.Y.Z`` 时）：
1. 汇总确认 ``STEPS`` 中的全部步骤（合并或剔除开发期自相抵消的中间变动）；
2. 将本文件复制并冻结为 ``releases/vX_Y_Z.py``（定义 ``RELEASE_VERSION = "X.Y.Z"``）；
3. 在 ``registry.py`` 的 ``FROZEN_RELEASE_MIGRATIONS`` 末尾追加该冻结版本段；
4. 将本文件的 ``STEPS`` 重置为空元组 ``()``，供下一轮开发重新累加。

注意：发版前执行 ``python -m iesplan.migrations --verify-release-ready`` 校验本文件已清空。
"""

from __future__ import annotations

import copy
import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.engine import Connection

_LEGACY_GENERATOR_PREFIX = "ies.generator.highs_milp@"
_NEW_GENERATOR_REF = "ies.generator.milp@1.0.0"
_HIGHS_SOLVER_PREFIX = "ies.solver.highs@"
_HIGHS_SOLVER_STRATEGY_MIN_VER = (1, 16, 3)
_HIGHS_SOLVER_TARGET_REF = "ies.solver.highs@1.16.3"


@dataclass(frozen=True, slots=True)
class PendingMigrationStep:
    """待发布版本段中的单个幂等迁移步骤。"""

    name: str
    summary: str
    upgrade: Callable[..., tuple[int, list[str]]]
    precheck: Callable[[Connection], list[str]] | None = None


def _parse_semver_tuple(raw: str) -> tuple[int, int, int] | None:
    core = raw.strip().split("+", 1)[0].split("-", 1)[0]
    parts = core.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def _can_align_official_milp_generator(conn: Connection, tables: set[str]) -> bool:
    """判断当前库是否可对齐至 ies.generator.milp@1.0.0（与 bootstrap_suite 替代规则一致）。"""
    if "local_artifacts" not in tables:
        return True
    milp_rows = conn.execute(
        text(
            "SELECT install_status, approval_status "
            "FROM local_artifacts "
            "WHERE kind = 'generator' AND stable_id = 'ies.generator.milp'"
        )
    ).mappings().all()
    if milp_rows:
        return any(
            row["approval_status"] == "approved" and row["install_status"] != "disabled"
            for row in milp_rows
        )
    legacy_rows = conn.execute(
        text(
            "SELECT source_origin, install_status "
            "FROM local_artifacts "
            "WHERE kind = 'generator' AND stable_id = 'ies.generator.highs_milp'"
        )
    ).mappings().all()
    if not legacy_rows:
        return True
    return all(
        row["source_origin"] == "offline_import" and row["install_status"] != "disabled"
        for row in legacy_rows
    )


def _resolve_alignable_highs_solver_ref(conn: Connection, tables: set[str]) -> str | None:
    """解析当前库可对齐的目标 ies.solver.highs@>=1.16.3 引用（不违背禁用态或非内置覆盖）。"""
    if "local_artifacts" not in tables:
        return _HIGHS_SOLVER_TARGET_REF
    rows = conn.execute(
        text(
            "SELECT version, source_origin, install_status, approval_status "
            "FROM local_artifacts "
            "WHERE kind = 'solver' AND stable_id = 'ies.solver.highs'"
        )
    ).mappings().all()
    if not rows:
        return _HIGHS_SOLVER_TARGET_REF
    # 仅对内置官方 offline_import 且处于已审批就绪态的记录直接对齐；
    # 管理员禁用、构建失败或非内置（local_upload / online_market）替代制品交由实例兼容/升级机制处理。
    if not all(
        row["source_origin"] == "offline_import"
        and row["approval_status"] == "approved"
        and row["install_status"] == "ready"
        for row in rows
    ):
        return None
    best_ready: tuple[tuple[int, int, int], str] | None = None
    for row in rows:
        raw_ver = str(row["version"] or "")
        ver = _parse_semver_tuple(raw_ver)
        if ver is not None and ver >= _HIGHS_SOLVER_STRATEGY_MIN_VER:
            if best_ready is None or ver > best_ready[0]:
                best_ready = (ver, f"{_HIGHS_SOLVER_PREFIX}{raw_ver}")
    if best_ready is not None:
        return best_ready[1]
    return _HIGHS_SOLVER_TARGET_REF


def _latest_calc_config_rows(
    conn: Connection,
    *,
    project_id: int | None = None,
) -> list[dict[str, Any]]:
    tables = set(sa_inspect(conn).get_table_names())
    if "calc_configs" not in tables or "projects" not in tables:
        return []
    where_clause = "WHERE p.status != 'deleted'"
    params: dict[str, Any] = {}
    if project_id is not None:
        where_clause += " AND p.id = :project_id"
        params["project_id"] = int(project_id)
    rows = conn.execute(
        text(
            "SELECT cc.project_id, cc.version, cc.content, cc.created_by "
            "FROM calc_configs cc "
            "JOIN ("
            "  SELECT project_id, MAX(version) AS max_ver "
            "  FROM calc_configs GROUP BY project_id"
            ") latest ON cc.project_id = latest.project_id AND cc.version = latest.max_ver "
            "JOIN projects p ON p.id = cc.project_id "
            f"{where_clause} "
            "ORDER BY cc.project_id"
        ),
        params,
    ).mappings().all()
    return [dict(row) for row in rows]


def _decode_json_obj(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return loaded if isinstance(loaded, dict) else None
    if isinstance(raw, dict):
        return copy.deepcopy(raw)
    return None


def _precheck_migrate_highs_milp_generator(conn: Connection) -> list[str]:
    tables = set(sa_inspect(conn).get_table_names())
    can_align_gen = _can_align_official_milp_generator(conn, tables)
    notices: list[str] = []
    for row in _latest_calc_config_rows(conn):
        content = _decode_json_obj(row["content"])
        if content is None:
            continue
        gen_ref = str(content.get("generator") or "")
        if gen_ref.startswith(_LEGACY_GENERATOR_PREFIX):
            if can_align_gen:
                notices.append(
                    f"project #{row['project_id']} calc_config v{row['version']}: "
                    f"will migrate {gen_ref} -> {_NEW_GENERATOR_REF}"
                )
            else:
                notices.append(
                    f"project #{row['project_id']} calc_config v{row['version']}: "
                    f"will retain {gen_ref} because ies.generator.milp is disabled or not installed "
                    "with a disabled/non-builtin legacy generator"
                )
    return notices


def _upgrade_migrate_highs_milp_generator(
    conn: Connection,
    *,
    project_id: int | None = None,
) -> tuple[int, list[str]]:
    """将全部未删除项目（含 active 与 archived）最新 calc_configs 的 ies.generator.highs_milp
    迁移至 ies.generator.milp@1.0.0。

    仅追加新 revision，绝不改写历史 revision、calc_snapshots 或 evidence；
    遵循与 bootstrap_suite 一致的非内置/禁用态保护：目标生成器未安装且旧生成器被禁用或为非内置替代时
    保留原引用与参数并输出提示；若配置使用旧版官方 ies.solver.highs（<1.16.3）且当前环境可对齐，
    无论原加速模式是否为 off 均同步对齐至目标官方求解器版本，仅当原 acceleration.mode='off'
    且对齐后求解器 >=1.16.3 时写入 options.solver.strategy='off'。
    """
    tables = set(sa_inspect(conn).get_table_names())
    if "calc_configs" not in tables or "projects" not in tables:
        return 0, []

    rows = _latest_calc_config_rows(conn, project_id=project_id)
    if not rows:
        return 0, []

    can_align_gen = _can_align_official_milp_generator(conn, tables)
    highs_target_ref = _resolve_alignable_highs_solver_ref(conn, tables)
    is_pg = conn.dialect.name == "postgresql"
    insert_sql = (
        "INSERT INTO calc_configs (project_id, version, content, created_by, created_at) "
        "VALUES (:pid, :ver, CAST(:content AS jsonb), :created_by, :now)"
        if is_pg
        else "INSERT INTO calc_configs (project_id, version, content, created_by, created_at) "
        "VALUES (:pid, :ver, :content, :created_by, :now)"
    )

    changed = 0
    notices: list[str] = []
    now = datetime.now(UTC)

    for row in rows:
        content = _decode_json_obj(row["content"])
        if content is None:
            continue
        gen_ref = str(content.get("generator") or "")
        if not gen_ref.startswith(_LEGACY_GENERATOR_PREFIX):
            continue

        pid = int(row["project_id"])
        if not can_align_gen:
            notices.append(
                f"project #{pid}: retained {gen_ref} because ies.generator.milp is disabled or "
                "not installed with a disabled/non-builtin legacy generator"
            )
            continue

        next_ver = int(row["version"]) + 1
        content["generator"] = _NEW_GENERATOR_REF

        was_accel_off = False
        options = content.get("options")
        if isinstance(options, dict):
            gen_opts = options.get("generator")
            if isinstance(gen_opts, dict) and "acceleration" in gen_opts:
                accel = gen_opts.pop("acceleration", None)
                if isinstance(accel, dict) and accel.get("mode") == "off":
                    was_accel_off = True
        else:
            options = {}
            content["options"] = options

        solver_ref = str(content.get("solver") or "")
        is_highs_solver = solver_ref.startswith(_HIGHS_SOLVER_PREFIX)
        solver_ver = (
            _parse_semver_tuple(solver_ref.split("@", 1)[1]) if is_highs_solver else None
        )
        solver_has_strategy = bool(
            is_highs_solver
            and solver_ver is not None
            and solver_ver >= _HIGHS_SOLVER_STRATEGY_MIN_VER
        )
        if is_highs_solver and not solver_has_strategy and highs_target_ref is not None:
            content["solver"] = highs_target_ref
            solver_has_strategy = True

        if was_accel_off:
            if is_highs_solver:
                if solver_has_strategy:
                    solver_opts = options.get("solver")
                    if not isinstance(solver_opts, dict):
                        solver_opts = {}
                        options["solver"] = solver_opts
                    solver_opts["strategy"] = "off"
                else:
                    notices.append(
                        f"project #{pid}: dropped legacy acceleration.mode='off' without setting "
                        f"solver.strategy because {solver_ref} cannot be aligned to >=1.16.3"
                    )
            else:
                notices.append(
                    f"project #{pid}: dropped legacy acceleration.mode='off' for non-HiGHS solver "
                    f"{solver_ref or '<none>'}"
                )

        conn.execute(
            text(insert_sql),
            {
                "pid": pid,
                "ver": next_ver,
                "content": json.dumps(content, ensure_ascii=False, sort_keys=True),
                "created_by": int(row["created_by"]),
                "now": now,
            },
        )
        changed += 1

    return changed, notices


def _precheck_add_post_solve_evaluation_tables(conn: Connection) -> list[str]:
    tables = set(sa_inspect(conn).get_table_names())
    notices: list[str] = []
    if "post_solve_eval_configs" not in tables:
        notices.append("will create table post_solve_eval_configs")
    if "post_solve_eval_runs" not in tables:
        notices.append("will create table post_solve_eval_runs")
    if "evidence_packages" in tables:
        cols = {c["name"] for c in sa_inspect(conn).get_columns("evidence_packages")}
        missing = sorted({"evidence_kind", "project_id", "post_solve_eval_run_id"} - cols)
        if missing:
            notices.append(f"will extend evidence_packages with columns {missing}")
    return notices


def _upgrade_add_post_solve_evaluation_tables(conn: Connection) -> tuple[int, list[str]]:
    """幂等新增算后评价配置/运行表并向后兼容扩展 evidence_packages（ADR-0026）。

    纯原生 SQL，严禁导入演进中的业务 ORM 模型，严禁改写历史已封存快照与既有证据行。
    """
    inspector = sa_inspect(conn)
    tables = set(inspector.get_table_names())
    is_pg = conn.dialect.name == "postgresql"
    json_col = "JSONB" if is_pg else "JSON"
    pk_col = "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY"
    ts_col = "TIMESTAMPTZ" if is_pg else "TIMESTAMP"
    changed = 0
    notices: list[str] = []

    if "post_solve_eval_configs" not in tables:
        conn.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS post_solve_eval_configs ("
                f"  id {pk_col},"
                f"  project_id BIGINT NOT NULL REFERENCES projects(id),"
                f"  name TEXT NOT NULL,"
                f"  evaluator_ref TEXT NOT NULL,"
                f"  parameters {json_col} NOT NULL,"
                f"  slot_bindings {json_col} NOT NULL,"
                f"  revision INTEGER NOT NULL DEFAULT 1,"
                f"  is_deleted BOOLEAN NOT NULL DEFAULT FALSE,"
                f"  created_by BIGINT NOT NULL REFERENCES users(id),"
                f"  created_at {ts_col} NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                f"  updated_at {ts_col} NOT NULL DEFAULT CURRENT_TIMESTAMP"
                f")"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_post_solve_eval_configs_project "
                "ON post_solve_eval_configs (project_id, is_deleted)"
            )
        )
        changed += 1
        notices.append("created table post_solve_eval_configs")

    if "post_solve_eval_runs" not in tables:
        conn.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS post_solve_eval_runs ("
                f"  id {pk_col},"
                f"  project_id BIGINT NOT NULL REFERENCES projects(id),"
                f"  config_id BIGINT NOT NULL REFERENCES post_solve_eval_configs(id),"
                f"  config_revision INTEGER NOT NULL,"
                f"  evaluator_ref TEXT NOT NULL,"
                f"  parameters_snapshot {json_col} NOT NULL,"
                f"  status TEXT NOT NULL,"
                f"  waiting_task_ids {json_col} NOT NULL DEFAULT '[]',"
                f"  resolved_inputs {json_col} NOT NULL DEFAULT '{{}}',"
                f"  termination_reason {json_col},"
                f"  created_by BIGINT NOT NULL REFERENCES users(id),"
                f"  created_at {ts_col} NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                f"  started_at {ts_col},"
                f"  finished_at {ts_col},"
                f"  CONSTRAINT ck_post_solve_eval_runs_status CHECK ("
                f"    status IN ('queued_waiting_upstream','queued','running',"
                f"               'completed','failed','skipped','cancelled')"
                f"  )"
                f")"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_post_solve_eval_runs_project "
                "ON post_solve_eval_runs (project_id, created_at DESC)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_post_solve_eval_runs_config "
                "ON post_solve_eval_runs (config_id, created_at DESC)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_post_solve_eval_runs_status "
                "ON post_solve_eval_runs (status)"
            )
        )
        changed += 1
        notices.append("created table post_solve_eval_runs")

    if "evidence_packages" in tables:
        cols = {c["name"]: c for c in sa_inspect(conn).get_columns("evidence_packages")}
        if "evidence_kind" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE evidence_packages "
                    "ADD COLUMN evidence_kind TEXT NOT NULL DEFAULT 'solve'"
                )
            )
            changed += 1
        if "project_id" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE evidence_packages "
                    "ADD COLUMN project_id BIGINT REFERENCES projects(id)"
                )
            )
            changed += 1
        if "post_solve_eval_run_id" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE evidence_packages "
                    "ADD COLUMN post_solve_eval_run_id BIGINT REFERENCES post_solve_eval_runs(id)"
                )
            )
            changed += 1
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_evidence_packages_post_solve_run "
                "ON evidence_packages (post_solve_eval_run_id)"
            )
        )
        if is_pg:
            if not cols["task_id"].get("nullable", True):
                conn.execute(text("ALTER TABLE evidence_packages ALTER COLUMN task_id DROP NOT NULL"))
                changed += 1
            if not cols["calc_snapshot_id"].get("nullable", True):
                conn.execute(
                    text("ALTER TABLE evidence_packages ALTER COLUMN calc_snapshot_id DROP NOT NULL")
                )
                changed += 1
            existing_ck = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE conrelid = 'evidence_packages'::regclass AND contype = 'c'"
                    )
                ).fetchall()
            }
            if "ck_evidence_packages_kind" not in existing_ck:
                conn.execute(
                    text(
                        "ALTER TABLE evidence_packages "
                        "ADD CONSTRAINT ck_evidence_packages_kind "
                        "CHECK (evidence_kind IN ('solve','post_solve_evaluation'))"
                    )
                )
                changed += 1
            if "ck_evidence_packages_kind_links" not in existing_ck:
                conn.execute(
                    text(
                        "ALTER TABLE evidence_packages "
                        "ADD CONSTRAINT ck_evidence_packages_kind_links CHECK ("
                        "  (evidence_kind = 'solve' AND task_id IS NOT NULL "
                        "   AND calc_snapshot_id IS NOT NULL) OR "
                        "  (evidence_kind = 'post_solve_evaluation' AND project_id IS NOT NULL "
                        "   AND post_solve_eval_run_id IS NOT NULL)"
                        ")"
                    )
                )
                changed += 1

    return changed, notices


#: 当前待发布版本段的有序幂等步骤清单（每次发版冻结后重置为空元组 ()）。
STEPS: tuple[PendingMigrationStep, ...] = (
    PendingMigrationStep(
        name="migrate_highs_milp_generator_to_milp",
        summary=(
            "将未删除项目（含 active 与 archived）最新 calc_configs 的 ies.generator.highs_milp "
            "迁移至 ies.generator.milp@1.0.0，在可对齐时同步更新官方 ies.solver.highs 版本，"
            "并仅在原 acceleration.mode='off' 且求解器 >=1.16.3 时写入 options.solver.strategy='off'"
        ),
        upgrade=_upgrade_migrate_highs_milp_generator,
        precheck=_precheck_migrate_highs_milp_generator,
    ),
    PendingMigrationStep(
        name="add_post_solve_evaluation_tables",
        summary=(
            "幂等新增 post_solve_eval_configs 与 post_solve_eval_runs 表，"
            "并向后兼容扩展 evidence_packages（新增 evidence_kind、project_id、"
            "post_solve_eval_run_id 单向外键及联合约束，零改写历史证据行）"
        ),
        upgrade=_upgrade_add_post_solve_evaluation_tables,
        precheck=_precheck_add_post_solve_evaluation_tables,
    ),
)


def precheck_next_release(conn: Connection) -> list[str]:
    """只读执行待发布版本段的全部预检钩子。"""
    notices: list[str] = []
    for step in STEPS:
        if step.precheck is not None:
            notices.extend(step.precheck(conn))
    return notices


def upgrade_next_release(
    conn: Connection,
    *,
    project_id: int | None = None,
) -> tuple[int, list[str]]:
    """按顺序执行待发布版本段的全部幂等步骤。"""
    total_changed = 0
    notices: list[str] = []
    for step in STEPS:
        if project_id is not None and "project_id" in inspect.signature(step.upgrade).parameters:
            changed, step_notices = step.upgrade(conn, project_id=project_id)
        else:
            changed, step_notices = step.upgrade(conn)
        total_changed += int(changed)
        notices.extend(step_notices)
    return total_changed, notices


__all__ = [
    "PendingMigrationStep",
    "STEPS",
    "precheck_next_release",
    "upgrade_next_release",
]
