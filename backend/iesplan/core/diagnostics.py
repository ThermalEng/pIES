"""诊断体系:诊断对象与诊断码目录。

设计约束见开发者指南 contracts.md:
- 诊断码格式 `<域>-<类别>-<三位序号>`(如 DATA-TS-001),码一旦发布即永久稳定;
- severity 取值 blocking | error | warning | info,blocking 为独立布尔与 severity 正交;
- 诊断码与消息键一一对应(如 DATA-TS-001 ↔ ies.diag.data.ts_dup);
- 后端只输出 code + message_key + params,不输出任何人类可读文案。

本模块只引用 04 第 5.3 节与第 9 节已登记的诊断码;新码集中在 NEW_DIAG_CODES 声明。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from dataclasses import replace as dc_replace
from datetime import UTC, datetime
from types import MappingProxyType

# ---------------------------------------------------------------------------
# 严重度常量
# ---------------------------------------------------------------------------
SEVERITY_BLOCKING = "blocking"
SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

SEVERITIES: tuple[str, ...] = (SEVERITY_BLOCKING, SEVERITY_ERROR, SEVERITY_WARNING, SEVERITY_INFO)

# ---------------------------------------------------------------------------
# 诊断码目录(04 文档已登记码,按域-类别-编号排列)
# ---------------------------------------------------------------------------

# CONN 域:连接/拓扑
CONN_NODE_ORPHAN = "CONN-NODE-001"  # 设备未连接到任何节点

# PARAM 域:参数校验
PARAM_RNG_OUT = "PARAM-RNG-003"  # 参数越界
PARAM_UNIT_MISMATCH = "PARAM-UNIT-002"  # 单位不匹配
PARAM_UNIT_INCONSISTENT = "PARAM-UNIT-003"  # 平衡方程量纲不一致(02 §2.4)
PARAM_CONFLICT = "PARAM-CONF-001"  # 参数相互冲突

# TASK 域:任务
TASK_QUEUED = "TASK-QUEUE-001"  # 已加入队列
TASK_COMPLETED = "TASK-COMPLETE-001"  # 任务完成
TASK_CANCELLED = "TASK-CANCEL-001"  # 任务取消
TASK_EXEC_UNAVAILABLE = "TASK-EXEC-001"  # 任务执行入口未实现/不可用(非求解失败)
TASK_SOLVE_FAILED = "TASK-SOLVE-001"  # 求解失败
TASK_RESOURCE_EXHAUSTED = "TASK-RESOURCE-001"  # 有直接证据的资源耗尽
TASK_TIMEOUT = "TASK-TIMEOUT-001"  # 超时
TASK_DATA_SNAPSHOT_MISSING = "TASK-DATA-001"  # 计算快照缺失

# RES 域:结果
RES_NUM_INVALID = "RES-NUM-001"  # 非数值结果

# EXPR 域:表达式引擎
EXPR_SYNTAX = "EXPR-SYN-001"  # 语法错误
EXPR_TYPE = "EXPR-TYP-001"  # 类型错误
EXPR_DIM = "EXPR-DIM-001"  # 量纲不一致
EXPR_SECURITY = "EXPR-SEC-001"  # 含禁止函数/白名单外标识符
EXPR_CODE = "EXPR-CODE-001"  # 变量未在 expr_context 中登记

# PERM 域:权限
PERM_DENIED = "PERM-DENIED-001"  # 无权限执行操作

# SYS 域:系统
SYS_STORE_CORRUPT = "SYS-STORE-001"  # 项目文件损坏
SYS_CFG_INVALID = "SYS-CFG-001"  # 配置无效(新码,见 NEW_DIAG_CODES)

# ---------------------------------------------------------------------------
# 新码集中声明(04 文档未登记、本实现新引入的码)
# ---------------------------------------------------------------------------
NEW_DIAG_CODES: dict[str, str] = {
    "RES-MISS-003": "请求的资源不存在",
    "SYS-STORE-004": "保存冲突:项目已在其他会话中修改(04 §9.2 表 E save_conflict 无码,在此登记)",
    # 项目计算基线(0.6.5 前置阶段事项 1): 创建时一次性固定的不可变口径
    "PROJ-BASE-001": "项目计算基线非法: {detail}",
    # 公共财务配置与规划配置(0.6.5 前置阶段事项 3): 不可变 revision 契约
    "PROJ-FIN-001": "公共财务配置非法: {detail}",
    "PROJ-FIN-002": "公共财务配置领域校验失败: {detail}",
    "PROJ-FIN-003": "公共财务配置引用不存在或已失效: {detail}",
    "PROJ-PLAN-001": "规划配置非法: {detail}",
    "PROJ-PLAN-002": "规划配置错误: {detail}",
    "PROJ-PLAN-003": "规划配置领域校验失败: {detail}",
    "PROJ-PLAN-004": "规划配置引用不存在或已失效: {detail}",
    # ies.device-data 1.0.0 契约(0.6.0): CSV 元数据/方言/列/时间/数值契约诊断
    "DATA-META-001": "元数据行缺失或重复: {key}(每个元数据键只能出现一次, 且只能在表头之前)",
    "DATA-META-002": "必需的 ies.device-data 元数据缺失: {key}",
    "DATA-META-003": "ies.device-data schema 标识或版本无法识别: {schema} {schema_version}",
    "DATA-META-004": "元数据枚举值非法: {field}={value}(允许 {allowed})",
    "DATA-META-011": (
        "ies.device-data 2.1.0 文件 source_mode 与设备接口声明的预定义来源模式"
        "不匹配: {column} 声明 {mode}, 文件 {source_mode}"
    ),
    "DATA-DIAL-001": "CSV 方言不符合 ies.device-data 契约: {detail}",
    "DATA-COL-004": "CSV 列重复: {column}",
    "DATA-COL-005": "CSV 缺少设备模型必需的 predefined interface 列: {column}",
    "DATA-COL-006": "列单位与设备模型声明不一致: {column} {actual} != {expected}",
    "DATA-COL-007": "数据列缺少 unit.<column> 单位声明: {column}",
    # DATA-VAL-001 同时是 DataValidationError 的包络码(HTTP 400, 见 services/dataset.py);
    # 此处按诊断语义登记(与 DIAG_MESSAGE_KEYS val_type_range 一致)。
    "DATA-VAL-001": "列值不符合设备模型 value_type 或范围: {column}",
    "DATA-VAL-002": "缺失值未在设备模型中声明允许: {column}",
    "DATA-STEP-001": "step 必须是非负十进制整数: {value}",
    "DATA-STEP-002": "原始文件 step 必须严格递增且不重复",
    "DATA-STEP-003": "计算文件 step 必须从 0 开始连续递增到 point_count-1",
    "DATA-STEP-004": "step 点数与期望不匹配: 期望 {expected}, 实际 {actual}",
    # 0.6.5 装配前口径: 原始输入不允许重采样/插值/补齐, 必须自 0 连续
    "DATA-STEP-005": (
        "装配前原始输入 step 必须从 0 开始连续递增到 N-1, 不允许稀疏/缺口: "
        "实际起始 {actual_start}, 实际截止 {actual_end}"
    ),
    "DATA-DAG-001": "数据集生成器配方依赖图中存在自环或循环依赖: {cycle}",
    "DATA-DAG-002": "数据集被下游数据生成器配方引用，禁止删除: {dependents}",
    "CONFIG-VAL-001": "计算配置校验失败(阻断性诊断,HTTP 422;包络码,见 api/config.py)",
    "API-REQ-001": (
        "请求体校验失败(422;FastAPI/Pydantic RequestValidationError 包络,"
        "见 main.py;业务域复用同码但 message_key 不同)"
    ),
    "API-REQ-003": "HTTP 请求异常包络(状态码与 detail 见 params)",
    # assembly 域诊断。消息键与修复键由 assembly.diags 自治维护；core 只承担
    # 宪法 §8.3 要求的稳定码登记，不持有装配业务文案或运行期可变注册状态。
    "ASM-SYN-001": "装配 YAML 解析失败或根节点类型非法",
    "ASM-SYN-002": "装配文件包含未知章节",
    "ASM-SYN-003": "装配格式版本不受支持",
    "ASM-SYN-004": "装配必填字段缺失",
    "ASM-SYN-005": "装配字段类型或枚举值非法",
    "ASM-SYN-006": "ies.assembly schema 标识无法识别",
    "ASM-SYN-007": "装配引用未固定精确版本",
    "ASM-SYN-009": "装配资源路径非法",
    "ASM-EDGE-001": "连接起点不是输出端口",
    "ASM-EDGE-002": "连接终点不是输入端口",
    "ASM-EDGE-003": "连接两端载能类型不一致",
    "ASM-EDGE-004": "连接两端物理量不一致",
    "ASM-EDGE-005": "连接两端单位量纲不可换算",
    "ASM-EDGE-006": "装配连接形成自环",
    "ASM-EDGE-007": "装配包含重复连接",
    "ASM-EDGE-008": "双向端口连接缺少确定方向",
    "ASM-REF-002": "设备模型未注册",
    "ASM-REF-003": "端口引用不存在",
    "ASM-INPUT-003": "设备参数值越界或不符合枚举",
    "ASM-INPUT-006": "参数未在设备模型中声明",
    "ASM-SOLV-006": "装配包含孤立设备或母线",
    "ASM-SOLV-007": "系统自由度提示",
    "ASM-PLAN-001": "规划表达式语法错误",
    "ASM-PLAN-002": "规划表达式量纲或币种不一致",
    "ASM-PLAN-003": "规划表达式引用未定义标识符或未实际产生的分量",
    "ASM-RES-001": "装配资源文件不可读",
    "ASM-TAR-001": "能源计费绑定非法",
    "ASM-OUT-001": "输出引用未定义设备或端口",
    "ASM-CONV-001": "旧项目形态无法映射到 ies.assembly 2.0.0",
    # 装配 2.0.0 接口网络纯协议校验(0.8.0 切片): 预定义绑定/财务/属性单位/不可连接端点
    "ASM-BIND-001": "预定义接口绑定非法(来源模式/数据引用/接口类型不匹配)",
    "ASM-FIN-001": "finance 精确引用/有效快照非法(引用形状/快照身份/解析)",
    "ASM-BIND-002": "设备成本绑定非法(实例缺席/类别/driver/量纲)",
    "ASM-INPUT-007": "设备属性单位与模型量纲不可换算",
    "ASM-INPUT-008": "设备参数未设置且未被规划变量接管",
    "ASM-EDGE-011": "连接端点不可连接(predefined/blind 永不进入 connections)",
    # 技术方程建模 2.0.0 contract(0.8.0 切片): 公共 AST 与数学贡献诊断
    "MOD-EQ-001": "方程表达式语法非法: {detail}",
    "MOD-EQ-002": "方程引用了未声明的标识符: {name}(只允许 properties/interfaces/equations.variables)",
    "MOD-EQ-003": "方程量纲/单位冲突: {detail}",
    "MOD-EQ-004": "方程存在循环引用: {cycle}",
    "MOD-EQ-005": "关系输出冲突: {detail}",
    "MOD-EQ-006": "状态变量缺少 initial 初值: {name}",
    "MOD-EQ-007": "非时变 property 被时间索引引用: {name}",
    "MOD-EQ-008": "方程引用了 blind 接口(不连接、不接收数据): {name}",
}

# ---------------------------------------------------------------------------
# 诊断码 ↔ 消息键映射(04 §5.1 规则 3:一一对应)
# ---------------------------------------------------------------------------
DIAG_MESSAGE_KEYS: dict[str, str] = {
    "API-REQ-003": "ies.error.http_exception",
    CONN_NODE_ORPHAN: "ies.diag.conn.node_orphan",
    PARAM_RNG_OUT: "ies.diag.param.rng_out",
    PARAM_UNIT_MISMATCH: "ies.diag.param.unit_mismatch",
    PARAM_UNIT_INCONSISTENT: "ies.diag.param.unit_mismatch",
    PARAM_CONFLICT: "ies.diag.param.conflict",
    TASK_QUEUED: "ies.diag.task.queued",
    TASK_COMPLETED: "ies.diag.task.completed",
    TASK_CANCELLED: "ies.diag.task.cancel_ok",
    TASK_EXEC_UNAVAILABLE: "ies.diag.task.exec_unavailable",
    TASK_SOLVE_FAILED: "ies.diag.task.solve_failed",
    TASK_RESOURCE_EXHAUSTED: "ies.diag.task.resource_exhausted",
    TASK_TIMEOUT: "ies.diag.task.timeout",
    TASK_DATA_SNAPSHOT_MISSING: "ies.diag.task.snapshot_missing",
    RES_NUM_INVALID: "ies.diag.res.invalid_nan",
    EXPR_SYNTAX: "ies.expr.syntax_error",
    EXPR_TYPE: "ies.expr.type_error",
    EXPR_DIM: "ies.expr.dim_mismatch",
    EXPR_SECURITY: "ies.expr.forbidden_fn",
    EXPR_CODE: "ies.expr.code_error",
    PERM_DENIED: "ies.diag.perm.denied",
    SYS_STORE_CORRUPT: "ies.diag.store.corrupt",
    SYS_CFG_INVALID: "ies.diag.store.config_invalid",
    "RES-MISS-003": "ies.diag.res.not_found",
    "SYS-STORE-004": "ies.diag.store.save_conflict",
    **{
        code: "ies.diag.data." + suffix
        for code, suffix in {
            "DATA-META-001": "meta_dup_or_missing",
            "DATA-META-002": "meta_missing_required",
            "DATA-META-003": "meta_schema_unknown",
            "DATA-META-004": "meta_enum_invalid",
            "DATA-META-011": "meta_source_mode_mismatch",
            "DATA-DIAL-001": "dialect_invalid",
            "DATA-COL-004": "col_duplicate",
            "DATA-COL-005": "col_required_missing",
            "DATA-COL-006": "col_unit_mismatch",
            "DATA-COL-007": "col_unit_declaration_missing",
            "DATA-VAL-001": "val_type_range",
            "DATA-VAL-002": "val_missing_not_allowed",
            "DATA-STEP-001": "step_invalid",
            "DATA-STEP-002": "step_not_monotonic",
            "DATA-STEP-003": "step_not_contiguous",
            "DATA-STEP-004": "step_count_mismatch",
            "DATA-STEP-005": "step_not_contiguous_raw",
            "DATA-DAG-001": "dag_cycle",
            "DATA-DAG-002": "dag_delete_blocked",
        }.items()
    },
}

# 每个码对应的修复建议键(独立于消息键维护)
DIAG_FIX_HINT_KEYS: dict[str, str] = {
    CONN_NODE_ORPHAN: "ies.fix.conn.node_orphan",
    PARAM_RNG_OUT: "ies.fix.param.rng_out",
    PARAM_UNIT_MISMATCH: "ies.fix.param.unit_mismatch",
    PARAM_UNIT_INCONSISTENT: "ies.fix.param.unit_mismatch",
    PARAM_CONFLICT: "ies.fix.param.conflict",
    TASK_EXEC_UNAVAILABLE: "ies.fix.task.exec_unavailable",
    TASK_SOLVE_FAILED: "ies.fix.task.solve_failed",
    TASK_RESOURCE_EXHAUSTED: "ies.fix.task.resource_exhausted",
    TASK_TIMEOUT: "ies.fix.task.timeout",
    TASK_DATA_SNAPSHOT_MISSING: "ies.fix.task.snapshot_missing",
    RES_NUM_INVALID: "ies.fix.res.invalid_nan",
    EXPR_SYNTAX: "ies.fix.expr.syntax_error",
    EXPR_TYPE: "ies.fix.expr.type_error",
    EXPR_DIM: "ies.fix.expr.dim_mismatch",
    EXPR_SECURITY: "ies.fix.expr.forbidden_fn",
    EXPR_CODE: "ies.fix.expr.code_error",
    PERM_DENIED: "ies.fix.perm.denied",
    SYS_STORE_CORRUPT: "ies.fix.store.corrupt",
    SYS_CFG_INVALID: "ies.fix.store.config_invalid",
    **{
        code: "ies.fix.data.device_data_contract"
        for code in (
            "DATA-META-001",
            "DATA-META-002",
            "DATA-META-003",
            "DATA-META-004",
            "DATA-META-011",
            "DATA-DIAL-001",
            "DATA-COL-004",
            "DATA-COL-005",
            "DATA-COL-006",
            "DATA-COL-007",
            "DATA-VAL-001",
            "DATA-VAL-002",
            "DATA-STEP-001",
            "DATA-STEP-002",
            "DATA-STEP-003",
            "DATA-STEP-004",
            "DATA-STEP-005",
            "DATA-DAG-001",
            "DATA-DAG-002",
        )
    },
}


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """一条用户可见的问题/提示数据(04 §5.4)。

    后端只产数据与消息键,不输出人类可读文案。字段与 04 §5.4 JSON 对齐,
    可序列化(JSON)、可入库(审计)、可跨版本保留(code 稳定)。

    本类型深度不可变:字段集合固定,构造后禁止赋值(FrozenInstanceError);
    params/location 经递归只读包装(任意嵌套 dict/list 均不可修改),
    ref_ids 为 tuple。需要变更字段时使用 ``replace()`` 或派生方法生成新对象。
    """

    code: str
    severity: str = SEVERITY_ERROR
    blocking: bool = False
    message_key: str = ""
    params: Mapping[str, object] = field(default_factory=dict)
    location: Mapping[str, object] | None = None
    fix_hint_key: str = ""
    ref_ids: tuple[str, ...] = ()
    occurred_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    source: str = ""
    trace_id: str = ""
    project_id: str = ""
    task_id: str = ""
    suppressed: bool = False

    def __post_init__(self) -> None:
        """补齐默认消息键与修复键,冻结容器并校验严重度取值(frozen 标准模式)。"""
        if self.severity not in SEVERITIES:
            raise ValueError(f"非法严重度: {self.severity!r},允许值 {SEVERITIES}")
        if not self.message_key:
            object.__setattr__(self, "message_key", DIAG_MESSAGE_KEYS.get(self.code, "ies.diag.generic"))
        if not self.fix_hint_key:
            object.__setattr__(self, "fix_hint_key", DIAG_FIX_HINT_KEYS.get(self.code, "ies.fix.generic"))
        if self.code not in DIAG_MESSAGE_KEYS and self.code not in NEW_DIAG_CODES:
            raise ValueError(f"未登记诊断码: {self.code!r};新码须在 NEW_DIAG_CODES 中声明")
        # 深度不可变: 容器字段统一冻结为只读视图(tuple/MappingProxyType)
        object.__setattr__(self, "params", _freeze_mapping(self.params))
        if self.location is not None:
            if not isinstance(self.location, Mapping):
                raise TypeError(
                    f"location 须为 Mapping 或 None,得到 {type(self.location).__name__}"
                )
            object.__setattr__(self, "location", _freeze_mapping(self.location))
        object.__setattr__(self, "ref_ids", tuple(self.ref_ids))

    def to_dict(self) -> dict:
        """序列化为 JSON 兼容字典(04 §5.4 结构)。

        返回值是独立副本: params/location 转回普通 dict/list(任意嵌套),
        可直接 json.dumps;修改返回值不影响诊断对象本身。
        """
        return {
            "code": self.code,
            "severity": self.severity,
            "blocking": self.blocking,
            "message_key": self.message_key,
            "params": _thaw_mapping(self.params),
            "location": _thaw_mapping(self.location) if self.location is not None else None,
            "fix_hint_key": self.fix_hint_key,
            "ref_ids": list(self.ref_ids),
            "occurred_at": self.occurred_at,
            "source": self.source,
            "trace_id": self.trace_id,
            "project_id": self.project_id,
            "task_id": self.task_id,
            "suppressed": self.suppressed,
        }

    def replace(self, **changes: object) -> Diagnostic:
        """返回替换指定字段后的新诊断对象(原对象不变)。

        等价 ``dataclasses.replace``,但容器字段(params/ref_ids/location)按
        构造语义重新冻结,调用方无需关心只读视图类型。
        """
        return dc_replace(self, **changes)

    def with_context(
        self,
        *,
        project_id: str | None = None,
        task_id: str | None = None,
        trace_id: str | None = None,
        source: str | None = None,
    ) -> Diagnostic:
        """跨层补充上下文(project/task/trace/source)的派生辅助方法。

        仅覆盖显式传入且当前为空的字段,已有上下文不被静默覆盖;
        未传入任何值时返回等价新对象。
        """
        updates: dict[str, str] = {}
        for name, value in (
            ("project_id", project_id),
            ("task_id", task_id),
            ("trace_id", trace_id),
            ("source", source),
        ):
            if value is not None and not getattr(self, name):
                updates[name] = value
        return self.replace(**updates) if updates else self.replace()


def _freeze_value(value: object) -> object:
    """递归冻结容器为只读视图(dict→MappingProxyType, list→tuple)。

    嵌套层级不受限: 任意深度的 dict/list 都被只读包装, 标量与元组原样保留,
    保证构造后无法通过任何途径修改 params/location 的内容(深度不可变)。
    """
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze_value(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_value(v) for v in value)
    return value


def _freeze_mapping(mapping: Mapping[str, object]) -> Mapping[str, object]:
    """把映射递归冻结为只读视图(任意嵌套 dict/list 一并只读化)。"""
    return _freeze_value(mapping)  # type: ignore[return-value]


def _thaw_value(value: object) -> object:
    """递归解冻单值(dict→普通 dict, tuple→list, 标量原样; 与 _freeze_value 互逆)。"""
    if isinstance(value, Mapping):
        return {k: _thaw_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw_value(v) for v in value]
    return value


def _thaw_mapping(mapping: Mapping[str, object]) -> dict[str, object]:
    """递归解冻为普通 dict/list(JSON 可序列化, 与 _freeze_value 互逆)。"""
    return {k: _thaw_value(v) for k, v in mapping.items()}


def make_diag(
    code: str,
    severity: str = SEVERITY_ERROR,
    message_key: str = "",
    fix_hint_key: str = "",
    *,
    blocking: bool | None = None,
    params: Mapping[str, object] | None = None,
    location: Mapping[str, object] | None = None,
    ref_ids: Sequence[str] | None = None,
    source: str = "",
    trace_id: str = "",
    project_id: str = "",
    task_id: str = "",
) -> Diagnostic:
    """便捷构造诊断对象。

    参数:
        code: 稳定诊断码(须在 DIAG_MESSAGE_KEYS 或 NEW_DIAG_CODES 中登记)。
        severity: 严重度(blocking/error/warning/info)。
        message_key: 文案键;缺省按 code 从目录推导。
        fix_hint_key: 修复建议键;缺省按 code 从目录推导。
        blocking: 是否阻断;None 时按严重度推导(blocking→True,其余 False)。
        其余关键字直接透传至 Diagnostic 字段。
    """
    if blocking is None:
        blocking = severity == SEVERITY_BLOCKING
    return Diagnostic(
        code=code,
        severity=severity,
        blocking=blocking,
        message_key=message_key,
        params=params or {},
        location=location,
        fix_hint_key=fix_hint_key,
        ref_ids=tuple(ref_ids or ()),
        source=source,
        trace_id=trace_id,
        project_id=project_id,
        task_id=task_id,
    )
