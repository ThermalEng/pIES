/**
 * 建模画布页面级文案（1.9.0 zh/en 双语）。
 */

import { getLocale, interpolate } from '../../i18n'

interface Entry {
  zh: string
  en: string
}

const TEXTS: Record<string, Entry> = {
  // 设备选框与分层库
  'panel.title': { zh: '设备原型选框', en: 'Device Palette' },
  'panel.hint': { zh: '拖拽到画布克隆为独立设备节点', en: 'Drag onto canvas to clone as a self-contained node' },
  'panel.load_failed': { zh: '设备原型库加载失败，可重试', en: 'Failed to load device prototypes. Retry available.' },
  'panel.retry': { zh: '重试', en: 'Retry' },
  'panel.none': { zh: '选框中暂无可用设备原型', en: 'No prototypes in palette' },
  'panel.pinned_group': { zh: '常用置顶', en: 'Pinned' },
  'panel.browse_more': { zh: '+ 从设备库挑选更多…', en: '+ Browse device library…' },
  'panel.cat.generation': { zh: '发电 / 产热产能', en: 'Generation' },
  'panel.cat.conversion': { zh: '能源转换', en: 'Conversion' },
  'panel.cat.storage': { zh: '储能装置', en: 'Storage' },
  'panel.cat.boundary': { zh: '外部边界 / 电网气网', en: 'Boundary / Grids' },
  'panel.cat.load': { zh: '用能负荷', en: 'Loads' },
  'panel.cat.network': { zh: '管网 / 传输', en: 'Network' },
  'panel.drawer_title': { zh: '设备原型库（已安装并启用）', en: 'Device Prototype Library (Installed & Enabled)' },
  'panel.drawer_all': { zh: '全部分类', en: 'All categories' },
  'panel.drawer_all_tiers': { zh: '全部分层', en: 'All tiers' },
  'panel.tier_generic': { zh: '通用设备 (generic)', en: 'Generic' },
  'panel.tier_specialized': { zh: '专业设备 (specialized)', en: 'Specialized' },
  'panel.pin_toggle': { zh: '置顶', en: 'Pin' },
  'panel.unpin_toggle': { zh: '取消置顶', en: 'Unpin' },
  'panel.in_palette_on': { zh: '常驻选框', en: 'In palette' },
  'panel.in_palette_off': { zh: '移出选框', en: 'Remove from palette' },
  'panel.add_to_canvas': { zh: '克隆到画布', en: 'Clone to canvas' },
  'panel.no_matches': { zh: '没有符合筛选条件的已启用设备原型', en: 'No matching enabled prototypes found' },

  // 画布与 Copy-on-Drop 通知
  'canvas.placeholder': { zh: '从左侧选框拖拽设备原型到画布，即可 Copy-on-Drop 克隆节点', en: 'Drag prototypes from the palette onto the canvas to Copy-on-Drop' },
  'canvas.drop_new': { zh: '克隆 {type} 到画布', en: 'Clone {type} to canvas' },
  'clone.unbound_title': {
    zh: '部分内置示例数据与项目分辨率不匹配，未自动绑定（请上传或手工绑定目标列）：',
    en: 'Some bundled seed datasets did not match the project resolution and remain unbound:',
  },
  'clone.unbound_title_currency': {
    zh: '部分原型示例价格与项目结算币种不同且未执行汇率换算，未自动绑定（请选择本地价格序列或重新拖入并勾选换算）：',
    en: 'Some bundled seed price series use a foreign currency and were not converted; they remain unbound:',
  },
  'clone.unbound_title_mixed': {
    zh: '部分原型示例数据未自动绑定：',
    en: 'Some bundled seed datasets were not automatically bound:',
  },
  'clone.unbound_item': {
    zh: '{slot}（示例 {csvRes} ≠ 项目 {projRes}）',
    en: '{slot} (seed {csvRes} != project {projRes})',
  },
  'clone.unbound_item_currency': {
    zh: '{slot}（示例币种 {quoteCur} ≠ 项目币种 {projCur}，请选择本地价格或勾选汇率换算）',
    en: '{slot} (seed {quoteCur} != project {projCur}; choose a local price series or enable FX conversion)',
  },

  // 工具栏
  'toolbar.zoom_in': { zh: '放大', en: 'Zoom in' },
  'toolbar.zoom_out': { zh: '缩小', en: 'Zoom out' },
  'toolbar.fit': { zh: '适应视图', en: 'Fit view' },
  'toolbar.validate': { zh: '校验', en: 'Validate' },
  'toolbar.validating': { zh: '校验中…', en: 'Validating…' },

  // 保存
  'save.button': { zh: '保存', en: 'Save' },
  'save.auto': { zh: '自动保存', en: 'Auto-save' },
  'save.dirty': { zh: '有未保存更改', en: 'Unsaved changes' },
  'save.saving': { zh: '保存中…', en: 'Saving…' },
  'save.saved': { zh: '已保存', en: 'Saved' },
  'save.error': { zh: '保存失败', en: 'Save failed' },
  'save.conflict': { zh: '保存冲突', en: 'Save conflict' },
  'save.conflict_reload': { zh: '加载服务器版本', en: 'Load server version' },

  // 预定义接口来源（多列共享数据集按 column 精确绑定）
  'source.section': { zh: '预定义接口数据绑定', en: 'Predefined Interface Bindings' },
  'source.hint': {
    zh: '支持绑定到项目多列共享数据集的指定列（column）。',
    en: 'Bind directly to a specific column of any compatible project dataset.',
  },
  'source.mode_none': { zh: '未设置', en: 'Not set' },
  'source.constant_value': { zh: '常量值', en: 'Constant value' },
  'source.version_choose': { zh: '选择数据集版本', en: 'Choose dataset version' },
  'source.version_empty': { zh: '项目暂无数据集版本', en: 'No dataset versions in this project' },
  'source.column': { zh: '数据列 (column)', en: 'Column' },
  'source.column_choose': { zh: '请选择数据列…', en: 'Select column…' },
  'source.column_auto': { zh: '（未指定列名）', en: '(No column selected)' },
  'source.column_pick_hint': {
    zh: '检测到多列数据集，请显式选择目标数据列后再参与计算。',
    en: 'Multiple columns found; explicitly choose a target column.',
  },
  'source.target_type': { zh: '预测目标类型', en: 'Prediction target type' },
  'source.loading': { zh: '数据集版本加载中…', en: 'Loading dataset versions…' },
  'source.load_failed': { zh: '数据集版本加载失败', en: 'Failed to load dataset versions' },
  'source.retry': { zh: '重试', en: 'Retry' },
  'source.version_saved': { zh: '已保存版本 {id}', en: 'Saved version {id}' },
  'source.value_required': { zh: '请输入完整绑定配置（数值或数据集版本）', en: 'Complete binding required (finite number or dataset version)' },
  'load.created_missing': { zh: '设备已保存，但读取结果中没有该设备，请重新加载', en: 'Device saved but absent from the read result. Reload the model.' },

  // 端口与连接
  'port.solar': { zh: '太阳辐射', en: 'Solar' },
  'port.environment': { zh: '环境', en: 'Environment' },
  'port.direction_out': { zh: '输出', en: 'Output' },
  'port.direction_in': { zh: '输入', en: 'Input' },
  'conn.from': { zh: '源', en: 'From' },
  'conn.to': { zh: '汇', en: 'To' },
  'conn.disconnect': { zh: '断开连接', en: 'Disconnect' },
  'conn.disconnect_ok': { zh: '连接已断开', en: 'Connection removed' },
  'conn.none_selected': { zh: '选择一条连接以查看详情', en: 'Select a connection to view details' },
  'conn.incompatible_type': { zh: '能源类型不兼容:{a} 与 {b} 类型不同', en: 'Energy type mismatch: {a} and {b} differ' },
  'conn.incompatible_direction': {
    zh: '连接方向不兼容:需从输出端(out,源)指向输入端(in,汇),当前为 {a} → {b}',
    en: 'Direction mismatch: must go from an output (source) to an input (sink), got {a} → {b}',
  },
  'conn.incompatible_same_device': { zh: '不能将设备连接到自身', en: 'Cannot connect a device to itself' },
  'conn.incompatible_duplicate': { zh: '这两个端口之间已存在相同连接', en: 'A connection already exists between these ports' },
  'conn.incompatible_solar': { zh: '太阳辐射端口为资源输入,不支持连线', en: 'Solar ports are resource inputs and cannot be wired' },
  'conn.port_missing': {
    zh: '节点未声明匹配的端口（类型/方向不兼容），请刷新或解锁「高级」查看接口定义',
    en: 'No matching port on node interfaces; refresh or unlock Advanced tab to inspect ports',
  },

  // 设备节点与侧栏
  'node.kind_existing': { zh: '存量', en: 'Existing' },
  'node.kind_new': { zh: '新增', en: 'New' },
  'node.capacity': { zh: '容量', en: 'Capacity' },
  'node.capacity_none': { zh: '未设数值参数', en: 'No numeric capacity' },

  'sidebar.title': { zh: '设备属性', en: 'Device properties' },
  'sidebar.source_proto': { zh: '复制来源原型', en: 'Cloned from prototype' },
  'sidebar.origin_custom': { zh: '独立节点（自定义/未绑定原型）', en: 'Standalone inline node' },
  'sidebar.duplicate': { zh: '复制节点', en: 'Duplicate node' },
  'sidebar.duplicate_ok': { zh: '已复制节点 {name}', en: 'Duplicated node {name}' },
  'sidebar.save_lib': { zh: '另存为我的原型', en: 'Save to Library' },
  'sidebar.save_lib_title': { zh: '将设备节点另存为我的设备原型', en: 'Save Device Node to My Library' },
  'sidebar.save_lib_slug': { zh: '原型标识 Slug（将生成 user.<namespace>.device.<slug>）', en: 'Prototype Slug (user.<namespace>.device.<slug>)' },
  'sidebar.save_lib_cat': { zh: '设备分类', en: 'Category' },
  'sidebar.save_lib_tier': { zh: '分层定位', en: 'Tier' },
  'sidebar.save_lib_tags': { zh: '标签（逗号分隔）', en: 'Tags (comma-separated)' },
  'sidebar.save_lib_rev': { zh: '原型修订号（可选，默认 r1）', en: 'Prototype Revision (optional, defaults to r1)' },
  'sidebar.save_lib_rev_placeholder': { zh: '留空默认 1，可填正整数覆盖/升级修订', en: 'Blank defaults to 1; positive integer to upgrade' },
  'sidebar.save_lib_rev_invalid': { zh: '修订号必须为正整数', en: 'Revision must be a positive integer' },
  'sidebar.save_lib_econ': { zh: '同时保存当前节点经济参数（economics）', en: 'Include node economics' },
  'sidebar.save_lib_seed': { zh: '将当前绑定的数据序列打包为默认示例数据', en: 'Bundle bound data series as seed CSV' },
  'sidebar.save_lib_ok': { zh: '已另存为设备原型 {id} (r{rev})', en: 'Saved to library as {id} (r{rev})' },
  'sidebar.tab_physical': { zh: '物理参数', en: 'Physical & Data' },
  'sidebar.tab_economics': { zh: '经济参数', en: 'Economics' },
  'sidebar.tab_advanced': { zh: '高级：端口与方程', en: 'Advanced: Ports & Equations' },
  'sidebar.adv_locked_note': {
    zh: '只读锁定中：修改端口接口或数学方程可能改变节点拓扑与物理方程语义。点击右侧「解锁编辑」后方可修改。',
    en: 'Locked read-only: editing ports or equations alters topology & physics. Unlock explicitly to edit.',
  },
  'sidebar.adv_unlock': { zh: '解锁编辑', en: 'Unlock Editing' },
  'sidebar.adv_lock': { zh: '重新锁定', en: 'Lock Read-Only' },
  'sidebar.adv_save': { zh: '保存端口与方程', en: 'Save Ports & Equations' },
  'sidebar.adv_saved': { zh: '高级端口与方程已保存', en: 'Advanced ports & equations saved' },
  'sidebar.adv_iface_entry_invalid': {
    zh: '端口 {key} 的声明必须为非空映射对象（YAML mapping）。',
    en: 'Interface {key} must be a non-null YAML mapping object.',
  },
  'sidebar.adv_connected_port_blocked': {
    zh: '端口 {ports} 当前仍有画布连线，请先断开关联连线后再修改或删除该端口。',
    en: 'Port(s) {ports} still have canvas connections; disconnect them before modifying or removing the port.',
  },
  'sidebar.adv_interfaces_label': { zh: '端口声明 (interfaces YAML / JSON)', en: 'Interfaces YAML / JSON' },
  'sidebar.adv_equations_label': { zh: '数学方程 (equations YAML / JSON)', en: 'Equations YAML / JSON' },
  'sidebar.delete_confirm': {
    zh: '确定删除设备 {name}？相关连接将一并删除。',
    en: 'Delete device {name}? Its connections will be removed too.',
  },
  'sidebar.params_none': { zh: '该设备未声明属性参数', en: 'This device declares no properties' },
  'sidebar.param_invalid': { zh: '取值应在 [{min}, {max}] 内', en: 'Value must be within [{min}, {max}]' },
  'sidebar.param_dict_incomplete': { zh: '请填写全部子项', en: 'Fill in all sub-values' },
  'sidebar.param_dict_invalid': { zh: '子项 {key} 不是有效数值', en: 'Sub-value {key} is not a valid number' },

  // 诊断
  'diag.title': { zh: '校验诊断', en: 'Validation diagnostics' },
  'diag.count': { zh: '{count} 条诊断', en: '{count} diagnostics' },
  'diag.empty': { zh: '校验通过,无诊断', en: 'Validation passed, no diagnostics' },
  'diag.locate': { zh: '定位', en: 'Locate' },
  'diag.close': { zh: '关闭诊断', en: 'Dismiss' },

  // 加载
  'load.loading': { zh: '模型加载中…', en: 'Loading model…' },
  'load.error': { zh: '模型加载失败:{reason}', en: 'Failed to load model: {reason}' },
}

export function lt(key: string, params?: Record<string, string | number>): string {
  const locale = getLocale()
  const entry = TEXTS[key]
  const template = entry ? (locale === 'zh' ? entry.zh : entry.en) : key
  return interpolate(template, params)
}
