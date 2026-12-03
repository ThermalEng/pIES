/**
 * pIES 前端领域类型定义。
 *
 * 与开发者指南中的领域模型及接口契约保持一致:
 * - 实体主键一律为 BIGINT,前端用 number。
 * - 时间字段一律 ISO8601 字符串(UTC),展示时经 lib/format 按用户时区格式化。
 * - 后端只输出 message_key + params,文案由前端 i18n 渲染(契约 P3)。
 */

// ---------------------------------------------------------------------------
// 通用基础
// ---------------------------------------------------------------------------

/** 实体主键(后端 BIGINT)。 */
export type EntityId = number

/** ISO8601 时间戳字符串。 */
export type ISO8601 = string

/** 分页结果(游标分页,与任务列表 API 语义一致)。 */
export interface PageResult<T> {
  items: T[]
  next_cursor: string | null
  limit: number
}

// ---------------------------------------------------------------------------
// 诊断与错误(与后端 core/diagnostics + core/errors 对齐)
// ---------------------------------------------------------------------------

/** 诊断严重度(04 §5.2):阻断 / 错误 / 警告 / 信息。 */
export type Severity = 'blocking' | 'error' | 'warning' | 'info'

/** 诊断定位信息。 */
export interface DiagnosticLocation {
  object_type: string
  object_id: string | null
  field: string | null
  row: number | number[] | null
}

/** 诊断对象(04 §5.4,后端统一产出,前端按 locale + message_key + params 渲染)。 */
export interface Diagnostic {
  code: string
  message_key: string
  params: Record<string, unknown>
  severity: Severity
  blocking: boolean
  location: DiagnosticLocation | null
  fix_hint_key: string | null
  ref_ids: string[]
  occurred_at: ISO8601
  source: string | null
  trace_id: string | null
  project_id: EntityId | null
  task_id: EntityId | null
  suppressed: boolean | null
}

/** 后端错误信封体 {"error": {...}}。 */
export interface ApiErrorBody {
  code: string
  message_key: string
  severity: Severity
  blocking: boolean
  params: Record<string, unknown>
  location: DiagnosticLocation | null
  fix_hint_key: string | null
  ref_ids: string[]
}

/** 前端统一抛出的 API 错误。 */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly severity: Severity
  readonly blocking: boolean
  readonly message_key: string
  readonly params: Record<string, unknown>
  readonly location: DiagnosticLocation | null
  readonly fix_hint_key: string | null
  readonly ref_ids: string[]

  constructor(status: number, body: ApiErrorBody | null, fallbackKey = 'ies.error.unknown') {
    super(body?.message_key ?? fallbackKey)
    this.name = 'ApiError'
    this.status = status
    this.code = body?.code ?? 'API-UNKNOWN'
    this.severity = body?.severity ?? 'error'
    this.blocking = body?.blocking ?? true
    this.message_key = body?.message_key ?? fallbackKey
    this.params = body?.params ?? {}
    this.location = body?.location ?? null
    this.fix_hint_key = body?.fix_hint_key ?? null
    this.ref_ids = body?.ref_ids ?? []
  }
}

// ---------------------------------------------------------------------------
// 账号与认证(U01 身份写入单元)
// ---------------------------------------------------------------------------

export type UserStatus = 'active' | 'disabled' | 'locked'

export interface User {
  id: EntityId
  username: string
  display_name: string
  /** 后端 UserOut 精简角色(admin / engineer / ''), 用于前端导航权限呈现。 */
  role: string
  status: UserStatus
  force_password_change: boolean
  credential_version: number
  last_login_at: ISO8601 | null
}

export interface LoginRequest {
  username: string
  password: string
}

export interface RegisterRequest {
  username: string
  display_name: string
  email?: string
  password: string
}

/** 登录页公开设置(无需认证; 不包含任何内部细节)。 */
export interface PublicAuthSettings {
  registration_enabled: boolean
}

// ---------------------------------------------------------------------------
// 项目(U03 项目写入单元)
// ---------------------------------------------------------------------------

export type ProjectStatus = 'active' | 'archived' | 'deleted'

export type Currency = 'CNY' | 'USD'

export type ProjectRole = 'owner'

export interface Project {
  id: EntityId
  name: string
  description: string | null
  status: ProjectStatus
  owner_id: EntityId
  currency: Currency
  project_baseline: { resolution: string; start_year: number; scenario_mode: string }
  schema_version: number
  current_draft_id: EntityId | null
  current_version_id: EntityId | null
  created_at: ISO8601
  updated_at: ISO8601 | null
  created_by: EntityId
  /** 草稿摘要(GET /projects/{id} 响应含 draft;缺省缺省时无)。 */
  draft?: ProjectDraft
  /** 当前登录用户在本项目的角色(列表接口冗余返回)。 */
  role?: ProjectRole
}

export type BaselineResolution = '15min' | '30min' | '1h'

export interface ProjectCreateInput {
  name: string
  description?: string
  currency: Currency
  /** 项目计算基线(创建必填, 创建后不可修改): 统一计算分辨率. */
  baseline_resolution: BaselineResolution
  /** 运行起始年(公历整数年, 创建必填; 闰年逐年按公历推导). */
  baseline_start_year: number
  /** 场景模式(当前仅 single). */
  baseline_scenario_mode: 'single'
}

export interface ProjectCloneInput {
  name?: string
  description?: string
}

export interface ProjectDraft {
  id: EntityId
  project_id: EntityId
  revision: number
  content_object_id: EntityId
  is_current: boolean
  updated_by: EntityId
  updated_at: ISO8601
  created_at: ISO8601
  /** 草稿数据集绑定清单(U03 dataset.bind 语义命令写入)。 */
  dataset_bindings?: Array<{
    dataset_version_id: number
    dataset_id?: number | null
    role?: string | null
    note?: string | null
  }>
  /**
   * 任务提交工作输入(任务对话框可编辑态的草稿侧副本, task.set_working_inputs
   * 写入/load-draft 载入; 缺席即无暂存, 对话框取默认空态)。
   * 键为 snake_case 业务名(见 TaskWorkingInputs, 与后端载入写入一致);
   * 值为冻结业务值原样或用户编辑原文, 显示形态由对话框 mapping 负责。
   */
  task_working_inputs?: TaskWorkingInputs | null
  system_equations?: Record<string, unknown>
  outputs?: Record<string, unknown>
}

/**
 * 任务提交工作输入的项目侧契约(草稿 task_working_inputs)。
 *
 * 键: task_type + 评价确认块(construction_period/operation_years/
 * discount_rate/construction_payments/maintenance_expenses) + 任务级参数
 * task_params({params: 内层}, 与冻结快照同形)。值: 载入时为冻结业务值
 * 原样(数字/清单/定点字符串), 编辑后为用户所填原文(含未完成态); 后端
 * 只做容器级存放、不解析, 提交边界严格解析。评价确认与 FinanceProfile
 * 和封闭 CalculationConfig 分离。
 */
export interface TaskWorkingInputs {
  task_type?: unknown
  construction_period?: unknown
  operation_years?: unknown
  discount_rate?: unknown
  construction_payments?: unknown
  maintenance_expenses?: unknown
  comparison?: unknown
  task_params?: unknown
}

/** 项目版本(与后端 project.version_to_dict 一一对应; 详情端点只返回版本元数据)。 */
export interface ProjectVersion {
  id: EntityId
  project_id: EntityId
  version_no: number
  name: string
  description: string | null
  created_by: EntityId
  created_at: ISO8601
  parent_version_id: EntityId | null
  source_draft_id: EntityId | null
  source_draft_revision: number | null
  reason: string
  /** 版本固化时的项目基线快照(分辨率/起始年/场景; 项目与版本均不声明时区)。 */
  project_baseline: {
    resolution: string
    start_year: number
    scenario_mode: string
  }
  currency: Currency
  schema_version: number
  content_object_id: EntityId
}

/** 创建项目版本输入(与后端 VersionCreateRequest 对应; reason 沿 manual_save 语义)。 */
export interface ProjectVersionCreateInput {
  name: string
  description?: string | null
  reason?: string
}

/**
 * 项目包导入提案(与后端 _proposal_to_dict 一一对应)。
 *
 * project_id 缺席语义: 确认前为 null(提案阶段不创建普通项目, 不得据此
 * 导航或预建展示); 确认成功后为新项目 id。
 */
export interface ImportProposal {
  id: EntityId
  project_id: EntityId | null
  proposer_id: EntityId
  status: string
  source_object_id: EntityId | null
  review_summary: Record<string, unknown> | null
  review_errors: Record<string, unknown> | null
  created_at: ISO8601 | null
}

/** 确认导入结果(与后端 {project, my_role} 对应)。 */
export interface ImportConfirmResult {
  project: Project
  myRole: string | null
}

/** 恢复历史版本结果(与后端 restore 响应 {version, draft} 对应)。 */
export interface VersionRestoreResult {
  version: ProjectVersion
  draftId: number
  draftRevision: number
}

/** 应用方案输入(任务引用 + 解标识; 参数与基线由服务端权威解析)。 */
export interface ApplySchemeInput {
  task_id: number
  solution_id: number
}

/** 应用方案结果(与后端 apply-result 响应 {version, draft} 对应)。 */
export interface ApplySchemeResult {
  version: ProjectVersion
  draftId: number
  draftRevision: number
}

/** 项目列表筛选参数。 */
export interface ProjectListParams {
  status?: ProjectStatus
  search?: string
  cursor?: string
  limit?: number
}

// ---------------------------------------------------------------------------
// 系统模型(设备模型 2.0: 项目草稿内容 model 节, 名键唯一事实)
// ---------------------------------------------------------------------------

/** 数值精度标记(算法默认精度 / 指标精度; 建模链 2.0 不再携带模型精度)。 */
export type Fidelity = 'low' | 'medium' | 'high'

/** 设备属性:存量(existing)或新增(new),规划选型的核心区分。 */
export type DeviceKind = 'existing' | 'new'

/** 2.0 设备实例(名键; 位置入 layout 节, 不在此处)。 */
export interface Device {
  name: string
  ref: string
  display_name: string
  device_type: string
  kind: DeviceKind
  /** 参数(容量、效率曲线、投资/运维成本等),键与模式版本由 schema_version 约定。 */
  params: Record<string, unknown>
}

export interface DeviceInput {
  device_type: string
  kind: DeviceKind
  name: string
  params?: Record<string, unknown>
}

/** 2.0 连接(名键; 只表达真实端点, 无类型/容量/损耗字段)。 */
export interface Connection {
  name: string
  from_device: string
  from_port: string
  to_device: string
  to_port: string
}

export interface ConnectionInput {
  name?: string
  from_device: string
  from_port: string
  to_device: string
  to_port: string
}

/** 草稿内容 model 节(2.0 唯一项目建模事实)。 */
export interface DraftModelSection {
  devices: Device[]
  connections: Connection[]
}

// ---------------------------------------------------------------------------
// 设备注册表(04 §2/§3, 与后端 selector.py 严格一致)
// ---------------------------------------------------------------------------

/**
 * 载能标识: 公开契约是开放字符串(device-model 载能形如 `^[a-z][a-z0-9_]*$`,
 * 见 assembly 数量映射 electricity/heat/cool/gas/water/data), 非封闭枚举。
 * 前端不得以固定成员表拒绝未知载能(未知仅影响展示文案与颜色回退)。
 */
export type EnergyCarrier = string

export type EngineeringLocale = 'zh-CN' | 'en-US'
export type LocalizedEngineeringText = Partial<Record<EngineeringLocale, string>>
export interface OptionEngineeringSemantics {
  label?: LocalizedEngineeringText
  description?: LocalizedEngineeringText
  impact?: LocalizedEngineeringText
}
export interface EngineeringSemantics {
  label?: LocalizedEngineeringText
  description?: LocalizedEngineeringText
  impact?: LocalizedEngineeringText
  direction?: LocalizedEngineeringText
  basis?: LocalizedEngineeringText
  example?: LocalizedEngineeringText
  options?: Record<string, OptionEngineeringSemantics>
  quantity_kind?: 'capacity_factor'
}
export interface PlatformSemanticsDoc {
  schema: string
  schema_version: string
  domains: Record<string, Record<string, EngineeringSemantics>>
}

export interface ParameterSpec {
  name: string
  unit: string | null
  min: number | null
  max: number | null
  /** 默认值:数值参数为 number, 结构化参数为对象(如 grid_connection.import_tariff={peak,flat,valley})。 */
  default: number | string | Record<string, number> | null
  engineering_semantics?: EngineeringSemantics
}

/** 接口类型(formats/device-model-yaml.md:121-141: in/out/bidirectional/predefined/blind)。 */
export type InterfaceDirection = 'in' | 'out' | 'bidirectional' | 'predefined' | 'blind'

/** 服务器端口声明(RR-P1-04: 来自设备 YAML 公开 descriptor, 前端画布按此渲染句柄)。 */
export interface DevicePortSpec {
  name: string
  direction: InterfaceDirection
  energy_carrier: EnergyCarrier
  unit?: string | null
  engineering_semantics?: EngineeringSemantics
}

export interface DeviceTypeSpec {
  type_id: string
  schema_version: string
  name_zh: string
  name_en: string
  energy_carriers: EnergyCarrier[]
  ports: DevicePortSpec[]
  parameters: Record<string, ParameterSpec>
}

// ---------------------------------------------------------------------------
// 数据集(U05 数据集写入单元)
// ---------------------------------------------------------------------------

export type DatasetStatus = 'draft' | 'published' | 'deprecated'

export type Timeline = 'hourly' | 'quarter_hourly' | 'daily' | 'monthly' | 'yearly' | 'custom'

export interface Dataset {
  id: EntityId
  /** NULL 表示共享/全局数据集。 */
  project_id: EntityId | null
  name: string
  description: string | null
  status: DatasetStatus
  default_license: string | null
  created_by: EntityId
  created_at: ISO8601
  updated_at: ISO8601 | null
}

/**
 * 数据集版本字段类型: 后端实际发布的完整集合(见
 * application/datasets/lifecycle.py 三处字段构造: 通用时间戳列 datetime /
 * 标准与非标准数值列 float / 设备数据 step 序号列 integer / 价格序列 price 列
 * decimal)。后端无类型注册表, 此联合即权威发布值集合; 从未发布的 int/text
 * 不再列入, integer/decimal 不得归一化为其他字面量。
 */
export type DatasetFieldType = 'datetime' | 'float' | 'integer' | 'decimal'

export interface DatasetField {
  name: string
  type: DatasetFieldType
  unit: string | null
  description?: string
}

export interface QualityReport {
  missing_rate: number | null
  outlier_rate: number | null
  interpolation_notes: string[] | null
  /** 价格序列对象 id（仅 ies.price-series 版本有；财务 ref 即填该值）。 */
  price_object_id: string | null
}

export interface DatasetVersion {
  id: EntityId
  dataset_id: EntityId
  version_no: number
  timeline: Timeline
  resolution: string
  fixed_utc_offset_minutes: number
  /** 字段定义(名称 -> 字段)。 */
  fields: Record<string, DatasetField>
  /** 字段单位表(与 fields 一一对应)。 */
  units: Record<string, string>
  quality_report: QualityReport | null
  provenance: Record<string, unknown> | null
  license: string | null
  created_by: EntityId
  created_at: ISO8601
  created_reason: string | null
}

export interface DatasetFile {
  id: EntityId
  object_id: EntityId
  dataset_version_id: EntityId
  file_kind: 'data' | 'header' | 'manifest' | 'metadata'
  format: 'parquet' | 'csv' | 'json'
  row_count: number
  size_bytes: number
  created_at: ISO8601
}

export interface DatasetUploadInput {
  project_id?: EntityId
  name: string
  description?: string
  timeline?: Timeline
  file: File
}

// ---------------------------------------------------------------------------
// 计算配置(U06, 0.12-A1 起 CalculationConfig revision)
// ---------------------------------------------------------------------------

/** 预测目标配置项(与后端 CalculationConfig.predictions 元素一致)。 */
export interface CalculationPrediction {
  target: { instance: string; interface: string }
  algorithm: string
  parameters: Record<string, unknown>
}

/** 并联后置评价器配置项(与后端 CalculationConfig.evaluators 元素一致)。 */
export interface CalculationEvaluator {
  evaluator: string
  parameters: Record<string, unknown>
}

/** 已发布 13 字段 CalculationConfig 全文(见 formats/calculation-config.md)。 */
export interface CalculationConfigBody {
  schema: string
  schema_version: string
  mode: string
  predictions: CalculationPrediction[]
  generator: string | null
  solver: string | null
  algorithm: string | null
  evaluators: CalculationEvaluator[]
  precision: 'low' | 'medium' | 'high'
  time_limit_seconds: number
  options: Record<string, unknown>
  seed: number | null
  outputs: string[]
}

/** 项目计算配置(不可变 revision;revision 即版本链序号)。 */
export interface CalcConfig {
  project_id: EntityId
  calculation_config: CalculationConfigBody
  revision: number
}

/** 计算配置保存输入。 */
export interface CalcConfigInput {
  calculation_config: CalculationConfigBody
}

// ---------------------------------------------------------------------------
// 任务(U07 任务写入单元 / 03 任务调度规格)
// ---------------------------------------------------------------------------

export type TaskType =
  | 'calc'
  | 'optimization'
  | 'uncertainty'
  | 'analysis'
  | 'import'
  | 'export'
  | 'report'
  | 'dataset_build'

export type TaskStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'cancelling'
  | 'cancelled'
  | 'timed_out'
  | 'failed'

/** 业务结局(与执行状态正交)。 */
export type TaskOutcome =
  | 'normal_completion'
  | 'no_recommendation'
  | 'no_feasible_multi_objective'
  | 'partial_batch'
  | 'restricted_results'
  | 'insufficient_evidence'

export interface TaskSummary {
  /** 尚无尝试行时为 null(后端原样发布; 界面仅消费 percent)。 */
  attempt_no: number | null
  percent: number | null
  stage: string | null
  queue_position: number | null
}

export interface Task {
  id: EntityId
  project_id: EntityId
  type: TaskType
  status: TaskStatus
  business_outcome: TaskOutcome | null
  /** 幂等键列可空(历史行真实存在 null); 比较时按缺席处理, 不伪造空串存入。 */
  idempotency_key: string | null
  calc_snapshot_id: EntityId | null
  requested_by: EntityId
  requested_at: ISO8601
  priority: number
  deadline: ISO8601 | null
  superseded_by_task_id: EntityId | null
  attempt_count: number
  max_attempts: number
  created_at: ISO8601
  updated_at: ISO8601 | null
  /** 是否存在可用证据包(RR-P1-05: 结果可用性是任务元数据, 不靠探测 404 猜测)。 */
  result_available: boolean
  /** 最新尝试完成时刻(ISO; 列表批量预取, 默认“完成最晚”的排序依据, 缺席为 null)。 */
  completed_at: string | null
  /** 最新证据包 id(列表批量预取, 无证据为 null, 不回退猜测)。 */
  latest_package_id: number | null
  /** 最新证据包状态(列表批量预取, 无证据为 null)。 */
  latest_evidence_status: string | null
  /** 列表接口返回的进度摘要(主来源仍是详情/轮询接口)。 */
  summary?: TaskSummary
}

export interface TaskListParams {
  project_id?: EntityId
  type?: TaskType
  status?: TaskStatus
  outcome?: TaskOutcome
  cursor?: string
  limit?: number
}

/** 评价确认付款条目(公开输入形态: t 为开工起整数年, ratio 为 JSON number)。 */
export interface EvaluationConstructionPayment {
  t: number
  ratio: number
}

/** 维护金额关联项(有序；组合项仍属于同一笔维护付款)。 */
export type EvaluationMaintenanceTerm =
  | {
      kind: 'scale_unit_cost'
      instance_id: string
      property: string
      unit_cost: { value: string; unit: string }
    }
  | {
      kind: 'cost_component_share'
      instance_id: string
      component: 'upfront_capex'
      ratio: number
    }

/** 评价确认维护条目(固定金额可为 "0"，关联项可省略；冻结统一为 terms 列表)。 */
export interface EvaluationMaintenanceExpense {
  year: number
  amount: string
  currency: string
  terms?: EvaluationMaintenanceTerm[]
}

export interface TaskCreateInput {
  project_id: EntityId
  type: TaskType
  /** 计算类任务必填: 本项目已保存 CalculationConfig 的 revision(冻结进快照)。 */
  config_revision?: number
  /** 计算类任务必填: 评价确认(E=K+N/折现率 0..1 比例/付款比例/维护清单, 均无默认值; 以顶层字段提交)。 */
  evaluation?: {
    evaluation_years: number
    construction_period: number
    operation_years: number
    discount_rate: number
    construction_payments: EvaluationConstructionPayment[]
    maintenance_expenses: EvaluationMaintenanceExpense[]
    comparison?: EvaluationComparison
  }
  priority?: number
  deadline?: ISO8601
  /** 客户端重试幂等键(可选, 项目作用域)。 */
  idempotency_key?: string | null
  /** 任务附加参数(如不确定性采样数)。 */
  params?: Record<string, unknown>
}

export interface TaskAttempt {
  attempt_no: number
  worker_id: string | null
  status: 'pending' | 'running' | 'succeeded' | 'failed' | 'stopped'
  stop_reason: string | null
  started_at: ISO8601 | null
  finished_at: ISO8601 | null
}

export interface TaskLease {
  /** 租约无对应尝试行时为 null(后端原样发布, 当前无界面消费者)。 */
  attempt_no: number | null
  acquired_by: string
  acquired_at: ISO8601
}

/** Deployment facts, not a per-task reservation or a memory forecast. */
export interface WorkerResourceUsage {
  source: 'cgroup_v2'
  scope: 'worker_cgroup'
  memory_limit: { status: 'limited' | 'unlimited' | 'unknown'; bytes: number | null }
  swap_limit: { status: 'limited' | 'unlimited' | 'unknown'; bytes: number | null }
  memory_current_bytes: number | null
  memory_peak_bytes: number | null
  swap_current_bytes: number | null
  oom_kill_count: number | null
}

export interface TaskProgress {
  task_id: EntityId
  status: TaskStatus
  /** 尚无尝试行时为 null(后端原样发布; 界面不消费此值)。 */
  attempt_no: number | null
  percent: number | null
  stage: string | null
  detail: Record<string, unknown> & { worker_resources?: WorkerResourceUsage }
  /** 进度行缺席时为 null(后端原样发布; 界面不消费此值)。 */
  updated_at: ISO8601 | null
  /** 数据来源(redis/pg),便于前端感知降级。 */
  source: 'redis' | 'pg'
  /** 租约过期重试中。 */
  retry?: boolean
}

export interface TaskBatch {
  parent_task_id: EntityId | null
  child_task_count: number
  children: Array<{ id: EntityId; status: TaskStatus }>
}

export interface CalcSnapshotSummary {
  id: EntityId
  random_seed: number | null
  /** 快照冻结的配置来源(旧快照无此标记时为 null)。 */
  config_revision: number | null
  config_project_id: number | null
}

export interface EvidencePackageSummary {
  package_id: EntityId
  object_id: EntityId
  status: 'complete' | 'partial' | 'invalid'
}

export interface TaskDetail extends Task {
  attempts: TaskAttempt[]
  current_lease: TaskLease | null
  progress: TaskProgress | null
  batch: TaskBatch | null
  outcome_note: string | null
  diagnostics: Diagnostic[]
  evidence: EvidencePackageSummary[]
  calc_snapshot: CalcSnapshotSummary | null
}

/** 任务冻结输入上下文(只读; 来自快照行投影, 非当前草稿)。 */
export interface TaskFrozenSnapshot {
  id: EntityId
  project_version_id: EntityId
  dataset_version_ids: EntityId[]
  /** 计算配置正文(含 task_params/config_ref，不断言其内部形态)。 */
  calc_config_snapshot: Record<string, unknown>
  /** 逐装配实例数学贡献(键为实例 id)。 */
  device_models: Record<string, unknown>
  /** 评价确认冻结块(年限/折现率/付款/维护/确认人/确认时间)。 */
  evaluation: Record<string, unknown>
  schema_version: string
  random_seed: number | null
}

/** 版本内容钉选的规划/财务引用(缺席为 null，不回退当前指针)。 */
export interface TaskFrozenRefs {
  planning_revision: number | null
  finance_profile_id: string | null
  finance_revision: number | null
}

export interface TaskInputs {
  task: { id: EntityId; type: TaskType; status: TaskStatus; calc_snapshot_id: EntityId | null }
  /** 无快照的任务为 null（非计算任务，无冻结输入可读）。 */
  snapshot: TaskFrozenSnapshot | null
  frozen_refs: TaskFrozenRefs
}

/** 选择任务载入工作草稿结果(与后端 load-draft 响应一一对应)。 */
export interface TaskDraftLoadResult {
  /** 新草稿 revision(各编辑页后续保存以此为准)。 */
  draftRevision: number
  /** 本次追加的计算配置 revision(冻结正文缺席时为 null, 配置链不动)。 */
  configRevision: number | null
}

// ---------------------------------------------------------------------------
// 结果(U09 结果写入单元)
// ---------------------------------------------------------------------------

export interface EvidencePackage {
  id: EntityId
  task_id: EntityId
  attempt_id: EntityId | null
  calc_snapshot_id: EntityId
  object_id: EntityId
  status: 'complete' | 'partial' | 'invalid'
  created_by: EntityId
  created_at: ISO8601
}

/** 四维有效性评估维度。 */
export type AssessmentDimension = 'physical' | 'optimality' | 'financial' | 'reliability'

export type AssessmentGrade = 'pass' | 'fail' | 'unknown'

export interface ResultAssessment {
  id: EntityId
  evidence_package_id: EntityId
  assessor: 'system' | 'human'
  assessed_by: EntityId | null
  dimension_physical: AssessmentGrade
  dimension_optimality: AssessmentGrade
  dimension_financial: AssessmentGrade
  dimension_reliability: AssessmentGrade
  overall_score: number | null
  comment: string | null
  detail: Record<string, unknown> | null
  created_at: ISO8601
}

export interface AssessmentInput {
  dimensions?: Partial<Record<AssessmentDimension, AssessmentGrade>>
  overall_score?: number
  comment?: string
}

export interface ResultIndex {
  id: EntityId
  project_id: EntityId
  project_version_id: EntityId
  evidence_package_id: EntityId
  assessment_id: EntityId | null
  is_latest: boolean
  created_at: ISO8601
}

export interface ResultSelection {
  id: EntityId
  project_id: EntityId
  result_index_id: EntityId
  selected_by: EntityId
  selected_at: ISO8601
  reason: string | null
  is_current: boolean
}

/** 指标数值(含物理合理区间与精度标记)。 */
export interface MetricValue {
  id: string
  /** 展示文案键(如 ies.metric.energy_balance)。 */
  label_key: string
  value: number | null
  unit: string | null
  precision: Fidelity | null
  bounds?: [number, number]
}

/** 逐时流(字段名与 02 §8 一致;数组形状 (n,),n=8760 或分辨率对应长度)。 */
export interface HourlyFlow {
  p_grid_buy?: Array<number | null>
  p_grid_sell?: Array<number | null>
  p_pv?: Array<number | null>
  p_bat_ch?: Array<number | null>
  p_bat_dis?: Array<number | null>
  soc?: Array<number | null>
  p_hp_heat?: Array<number | null>
  p_hp_cool?: Array<number | null>
  p_boiler?: Array<number | null>
  p_chiller?: Array<number | null>
  e_load?: Array<number | null>
  h_load?: Array<number | null>
  c_load?: Array<number | null>
  [field: string]: Array<number | null> | undefined
}

/** 结果包(证据包 + 指标 + 可选逐时流 + 诊断)。 */
export interface ResultBundle {
  evidence_package: EvidencePackage
  kpi: Record<string, MetricValue>
  hourly?: HourlyFlow
  /** 逐时时间轴元数据。 */
  axis?: { resolution: string; n: number; fixed_utc_offset_minutes: number }
  diagnostics: Diagnostic[]
}

/** 已封存财务评价块(0.12-T2; 后端原样投影, 前端只展示不重算)。 */
export interface FinancialEvaluationPayment {
  t: number
  ratio: string
  amount: string
}

export interface FinancialEvaluationYear {
  financial_year: number
  energy_net: string
  variable_om: string
  fixed_om: string
  maintenance: string
  demand_charge: string
  net: string
}

/** One frozen solved meter bill for one natural calendar month (no recomputation). */
export interface FinancialMonthlyDemand {
  billing_id: string
  charge_id: string
  calendar_year: number
  calendar_month: number
  financial_year: number
  peak_power: string
  peak_unit: string
  rate: { value: string; unit: string }
  charge: string
}

export interface FinancialEvaluationRow {
  year: number
  net: string
  discounted: string
  cumulative: string
  cumulative_discounted: string
}

/** 同次解税务事实(格式页映射表形状, 金额裸字符串, 只展示不重算)。 */
export interface FinancialTaxCashVatRow {
  pool: string
  month: number
  paid: string
  refund_claimed: string
  refund_arrived: string
  carry: string
  receivable: string
}

export interface FinancialTaxCashVatRuleRow {
  rule: string
  pool: string
  month: number
  output_tax: string
  deductible_input: string
}

export interface FinancialTaxCashRefund {
  pool: string
  period: number
  arrival_period: number
  amount: string
}

export interface FinancialTaxCashIncomeRow {
  rule: string
  year: number
  taxable_base: string
  loss_used: string
  loss_generated: string
  loss_expired: string
  assessed: string
  tax: string
}

export interface FinancialTaxCashDepreciation {
  rule: string
  base_from: { kind: 'upfront_capex_net'; finance_type: string }
    | { kind: 'maintenance_expense_net'; year: number; position: number }
    | { kind: 'asset'; id: string }
  year: number
  amount: string
}

export interface FinancialNetCashflow {
  id: string
  t: number
  direction: 'inflow' | 'outflow'
  amount: string
}

export interface FinancialTaxCashLossBalance {
  rule: string
  vintage_id: string
  year: number
  last_usable_year: number
  amount: string
}

export interface FinancialTaxCash {
  vat: FinancialTaxCashVatRow[]
  vat_rules: FinancialTaxCashVatRuleRow[]
  refunds: FinancialTaxCashRefund[]
  income: FinancialTaxCashIncomeRow[]
  depreciation: FinancialTaxCashDepreciation[]
  loss_balances: FinancialTaxCashLossBalance[]
  derived: FinancialDerivedTax[]
}

export type FinancialTimePoint =
  | { kind: 'financial_year'; year: number }
  | { kind: 'tax_month'; month: number }

/** Occurrence identity is (id, axis, period), not just the movement definition ID. */
export interface FinancialCashMovement {
  id: string
  axis: 'financial_year' | 'tax_month'
  period: number
  direction: 'inflow' | 'outflow'
  price_basis: 'tax_inclusive' | 'tax_exclusive'
  raw: string
  gross: string
  deductible_input: string
  net_basis: string
  output_tax: string
  net_revenue: string
  payments: Array<{ at: FinancialTimePoint; ratio: string; amount: string }>
  end_unpaid: string
}

export interface FinancialAsset {
  id: string
  basis: string
  capitalized_at: FinancialTimePoint
  available_from: number
  book_values: Array<{ year: number; value: string }>
}

export interface FinancialDerivedTax {
  rule: string
  axis: 'financial_year' | 'tax_month'
  period: number
  assessed: string
  payment_period: number
  paid: string
}

export interface FinancialConstructionUnit {
  unit_id: string
  instance_id: string
  mode: 'mandatory' | 'optional'
  built: boolean
  scales: Array<{ planning_variable_id: string; value: number; unit: string }>
}

/** Same-solve named cost facts. Amount strings are never recomputed by consumers. */
export interface FinancialCostItem {
  instance_id: string
  finance_type: string
  component: string
  item_id: string
  axis: 'scalar' | 'financial_year' | 'tax_month'
  period: number
  raw: string
  gross: string
  deductible_input: string
  net_basis: string
  unit: string
}

export interface FinancialNamedAmount {
  id: string
  axis: 'scalar' | 'financial_year' | 'tax_month'
  unit: string
  values: Array<{ period: number; value: string }>
}

export interface BaselineFact {
  unit: string
  axis: 'scalar' | 'financial_year' | 'tax_month'
  values: Array<string | number>
}

export interface ComparisonConfirmation {
  service_basis: string
  differences: string
}

export type BaselineSelector =
  | { kind: 'operation'; measure: 'energy_net' | 'fixed_om' | 'variable_om' | 'maintenance' | 'demand_charge' }
  | { kind: 'cashflow'; measure: 'net' }
  | { kind: 'amount'; id: string }
  | { kind: 'movement'; id: string; measure: 'gross' | 'net_basis' | 'net_revenue' | 'paid' }
  | { kind: 'asset'; id: string; measure: 'basis' | 'depreciation' | 'book_value' }
  | { kind: 'tax'; source: { kind: 'rule' | 'pool'; id: string }; measure:
    'output_tax' | 'deductible_input' | 'paid' | 'refund_confirmed' | 'refund_received' |
    'credit_balance' | 'receivable' | 'taxable_base' | 'loss_used' | 'assessed' }

export type EvaluationComparison =
  | { mode: 'absolute' }
  | { mode: 'reference' | 'difference'; comparability: ComparisonConfirmation } & (
    | { baseline: { kind: 'task_result'; task_id: number; evidence_id: number }; facts: Record<string, BaselineSelector> }
    | { baseline: { kind: 'declared'; currency: string; evaluation_years: number; annual_net_flows: string[] | null; facts: Record<string, BaselineFact> }; facts: Record<string, { kind: 'declared_fact'; id: string }> }
  )

export type FinancialComparison =
  | { mode: 'absolute' }
  | { mode: 'reference' | 'difference'; baseline_source: ({ kind: 'declared' } | {
    kind: 'task_result'; task_id: number; evidence_id: number; attempt_id: number | null; object_id: number
  }) & { selectors: Record<string, BaselineSelector | { kind: 'declared_fact'; id: string }> };
    comparability: ComparisonConfirmation; facts: Record<string, BaselineFact> } & (
    | { mode: 'reference' }
    | { mode: 'difference'; baseline_net_flows: string[]; evaluation_net_flows: string[] }
  )

export interface FinancialEvaluationBlock {
  status: string
  perspective?: string
  perspective_description?: string | null
  evaluation_years: number
  construction_period: number
  operation_years: number
  currency: string
  price_basis: string
  base_year: number
  discount_rate: number
  construction_total: string
  construction_total_unit: string
  annual_fixed_om: string
  payments_applied: FinancialEvaluationPayment[]
  net_cashflows: FinancialNetCashflow[]
  construction_units: FinancialConstructionUnit[]
  cost_items: FinancialCostItem[]
  amounts: FinancialNamedAmount[]
  cash_movements: FinancialCashMovement[]
  assets: FinancialAsset[]
  annual_operation: FinancialEvaluationYear[]
  monthly_demand: FinancialMonthlyDemand[]
  tax_cash: FinancialTaxCash
  annual_net_flows: string[]
  comparison: FinancialComparison
  evaluation: {
    rows: FinancialEvaluationRow[]
    npv: string
    npv_unit: string
    /** 仅 IRR/回收期数值为领域允许 null(状态字段仍必需)。 */
    irr: number | null
    irr_status: string
    static_payback: number | null
    static_status: 'recovered' | 'not_recovered' | 'not_applicable'
    dynamic_payback: number | null
    dynamic_status: 'recovered' | 'not_recovered' | 'not_applicable'
  }
}

/** 财务评价缺块原因(后端按可观察事实判定, 有块时为 null)。 */
export type FinancialAbsence =
  | 'outcome_not_normal'
  | 'evaluators_empty'
  | 'evaluator_failed'
  | 'solution_not_requested'
  | 'missing_unknown'
  | null

/** 并联评价器执行状态(1.2.0 单向流水线)。 */
export type EvaluatorRunStatus = 'succeeded' | 'failed' | 'timed_out' | 'cancelled' | 'skipped'

export interface EvaluatorResultError {
  code: string
  message: string
  detail?: string | Record<string, unknown> | null
}

export interface EvaluatorResultEntry {
  evaluator: string
  status: EvaluatorRunStatus
  contract: string | null
  error: EvaluatorResultError | null
  attempt_id: number | null
  finished_at: string | null
}

export interface EvaluationReportBlock {
  evaluator: string
  schema: string
  schema_version: string
  title: string
  metrics: Array<Record<string, unknown>>
  charts: unknown[]
  tables: unknown[]
  [key: string]: unknown
}

/** 证据候选(真实候选列表项; 选择用 index, 不按指标键反解)。 */
export interface EvidenceCandidate {
  index: number
}

/** 原快照资源引用(历史来源展示唯一依据; 无快照为 null)。 */
export interface SnapshotRefs {
  snapshot_id: number
  project_version_id: number
  dataset_version_ids: number[]
}

/** 规划解参数(封存解变量 × 冻结规划绑定, 值/单位原样)。 */
export interface PlanningSolutionParam {
  variable: string
  device_ref: string
  parameter: string
  value: number
  unit: string
}

/** 同次求解封存状态；未知数值为 null，不从任务完成推断最优性。 */
export interface SolverSummary {
  termination_reason: 'optimal' | 'time_limit' | 'infeasible' | 'unbounded' | 'not_solved'
  math_status: 'solved' | 'feasible' | 'infeasible' | 'unbounded' | 'numeric_failure' | 'not_solved'
  has_feasible_solution: boolean
  objective_value: number | null
  objective_unit: string
  best_bound: number | null
  relative_gap: number | null
}

/** 规划解读取(单解身份见后端结果契约 SINGLE_SOLUTION_ID; 无解为 null)。 */
export interface PlanningSolution {
  solution_id: number
  single_solution: boolean
  params: PlanningSolutionParam[]
  refs: {
    task_id: number
    calc_snapshot_id: number
    project_version_id: number
    evidence_package_id: number
    dataset_version_ids: number[]
  }
}

// ---------------------------------------------------------------------------
// 校验(四维有效性:数据/模型/求解/结果)
// ---------------------------------------------------------------------------

export interface ValidationResult {
  valid: boolean
  diagnostics: Diagnostic[]
  /** 基准方案可运行性确认状态(阻断级问题需显式确认)。 */
  baseline_confirmed?: boolean
}

// ---------------------------------------------------------------------------
// 导出
// ---------------------------------------------------------------------------

export interface ExcelExportInput {
  project_id: EntityId
  report_type?: 'excel'
  /** 报告所属任务(与所选证据同源, 调用方显式传入; 评估按此任务读取)。 */
  task_id: EntityId
  /** 当前所选任务的证据包，不回退到其他任务。 */
  evidence_package_id: EntityId
  include_hourly?: boolean
  include_diagnostics?: boolean
  /** 报告语言(与后端 ExcelExportRequest.lang 一致, 缺省 zh)。 */
  lang?: 'zh' | 'en'
}

export interface PackageExportInput {
  project_id: EntityId
  include_versions?: boolean
}

// ---------------------------------------------------------------------------
// 管理(admin)
// ---------------------------------------------------------------------------

export interface AdminUserRow extends User {
  project_count: number
}

/** 删除账号前展示的受影响项目清单。 */
export interface UserDeletePreview {
  user_id: EntityId
  username: string
  project_count: number
  /** 该账号拥有且未删除的项目(名称/id/状态)。 */
  projects: Array<{ id: EntityId; name: string; status: string }>
}

export interface AdminUserListParams {
  search?: string
  status?: UserStatus
  cursor?: string
  limit?: number
}

export interface StorageStats {
  total_bytes: number
  used_bytes: number
  object_count: number
  by_format: Record<string, number>
}

export interface HealthCheckEntry {
  status: 'ok' | 'degraded' | 'down'
  detail?: string
}

export interface HealthStatus {
  status: 'ok' | 'degraded' | 'down'
  version: string
  checks: Record<string, HealthCheckEntry>
}

/**
 * 审计记录(与后端 entry_to_dict 一一对应, snake_case; 无 project_id 查询
 * 语义, 不得把 entity_id 无对象类型地当作项目过滤)。
 */
export interface AuditEntry {
  id: number
  entity_type: string | null
  entity_id: number | null
  action: string
  actor_id: number | null
  actor_type: string | null
  occurred_at: ISO8601
  ip: string | null
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
  request_id: string | null
  trace_id: string | null
}

/** 审计查询参数(与 GET /admin/audit 查询参数一致, 精确过滤 + 游标分页)。 */
export interface AuditListParams {
  entity_type?: string
  entity_id?: number
  action?: string
  actor_id?: number
  actor_type?: string
  since?: ISO8601
  until?: ISO8601
  cursor?: string
  limit?: number
}
