# 设备目录

> 代码边界：`backend/iesplan/devices/`；文件契约：[设备模型 YAML 与设备原型包](../formats/device-model-yaml.md)

`devices` 拥有自包含工程设备原型（单文件 `.device.yaml` 与 `.device.zip` 原型包）的解析、五步入库校验、分类分层元数据提取与公开不可变描述符（`DeviceDescriptor`）。它是设备库中心、设备市场工程选型卡片与建模画布原型克隆（Copy-on-Drop）的唯一原型事实源。

## 职责与边界

- **拥有**：稳定设备原型 ID、本地化显示名、固有分类分层元数据（`category` 6 大工程功能类、`tier` 通用/专有分层、`tags` 标签）、标量 `properties`（默认值、单位、有效域与工程语义）、五类 `interfaces`（`in` / `out` / `bidirectional` / `predefined` / `blind`）、受限声明式 `equations`、同构默认 `asset_origin` / `predefined_interfaces`（仅 `constant`） / `regional_economics` 与规范化原型文档（不再持有或校验包内 `data/*.csv`）。
- **不拥有**：项目画布实例 ID 与坐标、项目内已克隆节点的后续局部修改、母线连接拓扑、地区通用税率与折旧制度（归 `finance`）、计算精度或求解器运行选项（归 `CalculationConfig`）。
- **单向克隆与零反向锁**：设备原型在拖入项目时一次性完整克隆为项目内自包含节点；项目装配与计算求解只读取项目节点自身内联定义，运行期不回查或反向锁定 `devices` 目录，调用方亦不得穿透读取物理文件路径。

## 校验门禁与设备库分层机制

1. **统一五步校验**：公共市场下载、本地 `.device.yaml` / `.device.zip` 导入、双模编辑器创建及项目画布「另存为设备库原型」共用同一正式解析器，统一校验 YAML 安全子集、分类枚举、参数/端口量纲、声明式方程、常值默认与多地区 `regional_economics` 二分经济预设。
2. **成员设备库与选框常驻分离**：本地生态目录按 `(kind: "device_model", stable_id)` 维护当前生效 `revision`，成员级独立维护已安装状态（`installed`）、画布选框常驻开关（`in_palette`，`generic` 默认开启、`specialized` 默认关闭）与星标置顶（`pinned`），从源头防止专有设备积累后挤占建模画布左侧选框。
3. **离线交付**：首次初始化从官方离线套件导入官方基础设备原型包。管理员可按普通制品启停或卸载原型，且停用或卸载不会影响已完成节点克隆的既有项目。

## 可规划储能模型规则

官方电池等储能原型通过统一方程契约同时支持固定参数运行与容量/功率规划优化：

- 储能状态以明确能量单位表达，容量、额定功率、初始状态、SOC 上下限与充放电效率采用仿射关系，禁止将待规划容量放在分母中形成双线性约束；
- 零容量表示无可用储能（初始电量同步归零），不伪造 SOC 比值或额外添加未声明的终期闭合约束。

## 新增设备原型流程

1. 按[设备模型 YAML 与设备原型包](../formats/device-model-yaml.md)编写原型定义，赋予带命名空间的稳定 ID（不含单设备语义版本）并选定 `category` 与 `tier`。
2. 定义 `properties`、五类 `interfaces` 与受限声明式 `equations`，按需补充默认 `asset_origin`、`predefined_interfaces`（仅 `constant`）与 `regional_economics`，并打包为 `.device.zip`（可含说明文档与 `assets/` 配图，禁止 `data/*.csv`）。
3. 通过五步校验入库，验证设备市场选型卡片、Copy-on-Drop 拖入画布、装配校验与计算链路全线贯通，无需修改前端、装配或生成器的设备类型分支表。
