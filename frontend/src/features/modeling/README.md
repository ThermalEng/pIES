# 建模 feature (`features/modeling`)

## 职责（1.9.0）

- 通过 `projects` 的唯一草稿命令通道（`PUT /api/projects/{pid}/draft`）读写自包含设备节点与拓扑连接：
  - `model.clone_prototype`（Copy-on-Drop，克隆原型结构、常值默认与匹配 `regional_economics`）
  - `model.upsert_device`（属性、预定义端口绑定、经济参数及高级端口/方程保存）
  - `model.duplicate_device` / `model.rename_device` / `model.remove_device`
  - `model.upsert_connection` / `model.remove_connection`
- 经 `POST /api/projects/{pid}/devices/{name}/save-to-library` 将自包含节点另存到当前成员设备库（`user.<ns>.device.<slug>`）。
- 向 `pages/ModelPage.tsx` 提供内聚经济参数编辑器组件 `DeviceEconomicsEditor`。
