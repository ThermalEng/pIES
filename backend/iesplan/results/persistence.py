"""结果域 repository SQL 实现（证据/索引/选中/报告表，归属 results）。

实现规则：
- 证据包与选中记录只 INSERT（不可变）；索引 latest 切换与选中 current
  切换在同事务内完成（旧行翻转 + 新行插入），savepoint 语义由调用方
  事务保证；绝不 commit/rollback。
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    func,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from iesplan.db import (
    Base,
    bigint_pk,
)
from iesplan.results.contracts import (
    EvidencePackageRecord,
    ReportRecord,
    ResultIndexRecord,
    ResultSelectionRecord,
)


def _iso(value: datetime | None) -> str | None:
    """ORM 时间 → 记录字符串（原样 isoformat，不增减时区后缀）。"""
    return value.isoformat() if value is not None else None


def _row_to_evidence(row: EvidencePackage) -> EvidencePackageRecord:
    return EvidencePackageRecord(
        id=row.id,
        task_id=row.task_id,
        calc_snapshot_id=row.calc_snapshot_id,
        object_id=row.object_id,
        status=row.status,
        attempt_id=row.attempt_id,
        created_by=row.created_by,
        created_at=_iso(row.created_at),
    )


def _row_to_index(row: ResultIndex) -> ResultIndexRecord:
    return ResultIndexRecord(
        id=row.id,
        project_id=row.project_id,
        project_version_id=row.project_version_id,
        evidence_package_id=row.evidence_package_id,
        is_latest=row.is_latest,
        created_at=_iso(row.created_at),
    )


def _row_to_selection(row: ResultSelection) -> ResultSelectionRecord:
    return ResultSelectionRecord(
        id=row.id,
        project_id=row.project_id,
        result_index_id=row.result_index_id,
        selected_by=row.selected_by,
        reason=row.reason,
        is_current=row.is_current,
        selected_at=_iso(row.selected_at),
    )


def _row_to_report(row: Report) -> ReportRecord:
    return ReportRecord(
        id=row.id,
        project_id=row.project_id,
        report_type=row.report_type,
        object_id=row.object_id,
        status=row.status,
        generated_by_task_id=row.generated_by_task_id,
        generated_by=row.generated_by,
    )


# ---------------------------------------------------------------------------
# 证据包
# ---------------------------------------------------------------------------


def create_evidence(
    db: Session,
    *,
    task_id: int,
    calc_snapshot_id: int,
    object_id: int,
    status: str,
    attempt_id: int | None = None,
    created_by: int = 0,
) -> EvidencePackageRecord:
    """创建证据包行（不可变，只 INSERT）。"""
    row = EvidencePackage(
        task_id=task_id,
        calc_snapshot_id=calc_snapshot_id,
        object_id=object_id,
        status=status,
        attempt_id=attempt_id,
        created_by=created_by,
    )
    db.add(row)
    db.flush()
    return _row_to_evidence(row)


def get_evidence(db: Session, package_id: int) -> EvidencePackageRecord | None:
    """按主键取证据包；不存在返回 None。"""
    row = db.get(EvidencePackage, package_id)
    return _row_to_evidence(row) if row is not None else None


def latest_evidence_for_task(db: Session, task_id: int) -> EvidencePackageRecord | None:
    """取任务最新证据包（id 倒序首个）；无返回 None。"""
    row = db.execute(
        select(EvidencePackage)
        .where(EvidencePackage.task_id == task_id)
        .order_by(EvidencePackage.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    return _row_to_evidence(row) if row is not None else None


def list_evidence_for_tasks(db: Session, task_ids: Collection[int]) -> list[EvidencePackageRecord]:
    """多任务的证据包行（id 升序；项目包导出归档用）。

    任务归属由调用方经 tasks 域解析；空输入返回空清单。
    """
    if not task_ids:
        return []
    rows = (
        db.execute(
            select(EvidencePackage).where(EvidencePackage.task_id.in_(task_ids)).order_by(EvidencePackage.id)
        )
        .scalars()
        .all()
    )
    return [_row_to_evidence(row) for row in rows]


def list_package_index(db: Session, package_id: int) -> list[ResultIndexRecord]:
    """证据包结果索引行（项目包导出归档用）。"""
    rows = (
        db.execute(select(ResultIndex).where(ResultIndex.evidence_package_id == package_id)).scalars().all()
    )
    return [_row_to_index(row) for row in rows]


def evidence_statuses_for_tasks(db: Session, task_ids: Collection[int]) -> dict[int, str]:
    """批量取任务的证据包状态（每个任务取最新一个；无证据的任务不在返回中）。"""
    rows = (
        db.execute(
            select(EvidencePackage)
            .where(EvidencePackage.task_id.in_(task_ids))
            .order_by(EvidencePackage.id.desc())
        )
        .scalars()
        .all()
    )
    statuses: dict[int, str] = {}
    for row in rows:
        statuses.setdefault(row.task_id, row.status)
    return statuses


def latest_evidence_for_tasks(db: Session, task_ids: Collection[int]) -> dict[int, tuple[int, str]]:
    """批量取任务最新证据包（id 倒序首个的包 id + 状态；无证据不在返回中）。

    任务列表选择器选项与结果深链映射的读模型扩展：一次查询，
    不逐任务读证据包。
    """
    if not task_ids:
        return {}
    rows = (
        db.execute(
            select(EvidencePackage)
            .where(EvidencePackage.task_id.in_(task_ids))
            .order_by(EvidencePackage.id.desc())
        )
        .scalars()
        .all()
    )
    latest: dict[int, tuple[int, str]] = {}
    for row in rows:
        latest.setdefault(row.task_id, (row.id, row.status))
    return latest


# ---------------------------------------------------------------------------
# 索引 / 选中
# ---------------------------------------------------------------------------


def point_index_latest(
    db: Session,
    *,
    project_id: int,
    project_version_id: int,
    evidence_package_id: int,
) -> ResultIndexRecord:
    """将版本索引指向新证据（同证据直接返回；新证据则旧 latest 翻转后插入新行）。"""
    existing = db.execute(
        select(ResultIndex).where(
            ResultIndex.project_version_id == project_version_id,
            ResultIndex.is_latest.is_(True),
        )
    ).scalar_one_or_none()
    if existing is not None and existing.evidence_package_id == evidence_package_id:
        return _row_to_index(existing)
    if existing is not None:
        existing.is_latest = False
        db.flush()
    row = ResultIndex(
        project_id=project_id,
        project_version_id=project_version_id,
        evidence_package_id=evidence_package_id,
        is_latest=True,
    )
    db.add(row)
    db.flush()
    return _row_to_index(row)


def latest_index_for_version(db: Session, project_version_id: int) -> ResultIndexRecord | None:
    """取版本最新索引行；无返回 None。"""
    row = db.execute(
        select(ResultIndex).where(
            ResultIndex.project_version_id == project_version_id,
            ResultIndex.is_latest.is_(True),
        )
    ).scalar_one_or_none()
    return _row_to_index(row) if row is not None else None


def get_index(db: Session, index_id: int) -> ResultIndexRecord | None:
    """按主键取结果索引；不存在返回 None。"""
    row = db.get(ResultIndex, index_id)
    return _row_to_index(row) if row is not None else None


def current_selection(db: Session, project_id: int) -> ResultSelectionRecord | None:
    """取项目当前选中；无返回 None。"""
    row = db.execute(
        select(ResultSelection).where(
            ResultSelection.project_id == project_id,
            ResultSelection.is_current.is_(True),
        )
    ).scalar_one_or_none()
    return _row_to_selection(row) if row is not None else None


def select_result(
    db: Session,
    *,
    project_id: int,
    result_index_id: int,
    selected_by: int,
    reason: str | None = None,
) -> ResultSelectionRecord:
    """选中结果（旧 current 翻转后插入新行，同事务完成）。"""
    old = db.execute(
        select(ResultSelection).where(
            ResultSelection.project_id == project_id,
            ResultSelection.is_current.is_(True),
        )
    ).scalar_one_or_none()
    if old is not None:
        old.is_current = False
    row = ResultSelection(
        project_id=project_id,
        result_index_id=result_index_id,
        selected_by=selected_by,
        reason=reason,
        is_current=True,
    )
    db.add(row)
    db.flush()
    return _row_to_selection(row)


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def create_report(
    db: Session,
    *,
    project_id: int,
    report_type: str,
    object_id: int,
    generated_by: int,
    generated_by_task_id: int | None = None,
) -> ReportRecord:
    """创建报告行。"""
    row = Report(
        project_id=project_id,
        report_type=report_type,
        object_id=object_id,
        generated_by=generated_by,
        generated_by_task_id=generated_by_task_id,
    )
    db.add(row)
    db.flush()
    return _row_to_report(row)


def list_reports(db: Session, project_id: int) -> list[ReportRecord]:
    """取项目全部报告（id 升序）。"""
    rows = (
        db.execute(select(Report).where(Report.project_id == project_id).order_by(Report.id)).scalars().all()
    )
    return [_row_to_report(row) for row in rows]


def count_reports(db: Session) -> int:
    """报告总数。"""
    return int(db.execute(select(func.count(Report.id))).scalar() or 0)


def publish_result_index(
    db: Session,
    *,
    project_id: int,
    project_version_id: int,
    evidence_package_id: int,
    only_if_latest_owner_task_id: int | None = None,
) -> int:
    """Publish ResultIndex while preserving newer tasks' is_latest on retry."""
    current_latest = (
        db.execute(
            select(ResultIndex).where(
                ResultIndex.project_version_id == project_version_id,
                ResultIndex.is_latest.is_(True),
            )
        )
        .scalars()
        .all()
    )
    promote_latest = True
    if only_if_latest_owner_task_id is not None and current_latest:
        latest_ev_ids = [row.evidence_package_id for row in current_latest]
        latest_task_ids = set(
            db.execute(
                select(EvidencePackage.task_id).where(EvidencePackage.id.in_(latest_ev_ids))
            )
            .scalars()
            .all()
        )
        if latest_task_ids != {only_if_latest_owner_task_id}:
            promote_latest = False
    if promote_latest and current_latest:
        for existing in current_latest:
            existing.is_latest = False
        db.flush()
    row = ResultIndex(
        project_id=project_id,
        project_version_id=project_version_id,
        evidence_package_id=evidence_package_id,
        is_latest=promote_latest,
    )
    db.add(row)
    db.flush()
    return int(row.id)


# ---------------------------------------------------------------------------
# ORM 表定义: Wave2A 由 iesplan.models.result 迁入, 表真相归本域所有。
# ---------------------------------------------------------------------------


class EvidencePackage(Base):
    """证据包(不可变, 01 §8.1)。"""

    __tablename__ = "evidence_packages"

    id: Mapped[int] = bigint_pk()
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    attempt_id: Mapped[int | None] = mapped_column(ForeignKey("task_attempts.id"))
    calc_snapshot_id: Mapped[int] = mapped_column(ForeignKey("calc_snapshots.id"), nullable=False)
    object_id: Mapped[int] = mapped_column(ForeignKey("objects.id"), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('complete','partial','invalid')", name="ck_evidence_packages_status"
        ),
        Index("idx_evidence_packages_task", "task_id"),
        Index("idx_evidence_packages_snapshot", "calc_snapshot_id"),
    )


class ResultIndex(Base):
    """结果索引(指向版本最新证据包, 01 §8.3)。"""

    __tablename__ = "result_index"

    id: Mapped[int] = bigint_pk()
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False)
    project_version_id: Mapped[int] = mapped_column(ForeignKey("project_versions.id"), nullable=False)
    evidence_package_id: Mapped[int] = mapped_column(ForeignKey("evidence_packages.id"), nullable=False)
    is_latest: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sa.text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )

    __table_args__ = (
        Index(
            "uq_result_index_latest",
            "project_version_id",
            unique=True,
            postgresql_where=sa.text("is_latest"),
            sqlite_where=sa.text("is_latest"),
        ),
        Index("idx_result_index_project", "project_id", sa.text("project_version_id DESC")),
    )


class ResultSelection(Base):
    """结果选中(业务索引, 追加式, 01 §8.4)。"""

    __tablename__ = "result_selections"

    id: Mapped[int] = bigint_pk()
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False)
    result_index_id: Mapped[int] = mapped_column(ForeignKey("result_index.id"), nullable=False)
    selected_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    selected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    reason: Mapped[str | None] = mapped_column(Text)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sa.text("true"))

    __table_args__ = (
        Index(
            "uq_result_selections_current",
            "project_id",
            unique=True,
            postgresql_where=sa.text("is_current"),
            sqlite_where=sa.text("is_current"),
        ),
        Index("idx_result_selections_project", "project_id", sa.text("selected_at DESC")),
    )


class Report(Base):
    """报告(Excel 等报告对象引用, 01 §8.5)。"""

    __tablename__ = "reports"

    id: Mapped[int] = bigint_pk()
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False)
    report_type: Mapped[str] = mapped_column(Text, nullable=False)
    object_id: Mapped[int] = mapped_column(ForeignKey("objects.id"), nullable=False)
    generated_by_task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    generated_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("report_type IN ('excel','pdf','html')", name="ck_reports_type"),
        CheckConstraint("status IN ('generating','ready','failed')", name="ck_reports_status"),
        Index("idx_reports_project", "project_id", sa.text("generated_at DESC")),
    )


#: 本域拥有的不可变表(仅 INSERT, 禁止 UPDATE/DELETE)
IMMUTABLE_TABLES: tuple[str, ...] = ("evidence_packages",)
