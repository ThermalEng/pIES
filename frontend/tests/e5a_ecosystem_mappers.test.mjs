/**
 * E5a 开放生态纯映射、YAML 表单双向同步、Schema 参数抽取与 i18n 契约单测。
 */

import assert from 'node:assert/strict'
import { parse as parseYaml } from 'yaml'
import { createRequire } from 'node:module'
globalThis.require = createRequire(import.meta.url)

const {
  formatArtifactDiagnostics,
  mergeCatalogEntries,
  parseDeviceFormFromText,
  patchDeviceFormInText,
  pickLocalizedDoc,
  resolveArtifactLifecycleStatus,
} = await import('../src/features/customization/index.ts')
const {
  PROBLEM_TYPE_SUBSUMED_BY,
  assessGeneratorSolverPair,
  coerceSchemaFieldValue,
  extractSchemaFields,
  formatProblemTypeLabel,
  isGeneratorMathModel,
  isSolverMathModel,
  problemTypeSupported,
} = await import('../src/features/config/index.ts')
const { PAGE_MESSAGES_EN, PAGE_MESSAGES_ZH, pt } = await import('../src/i18n/pageMessages.ts')
const { messagesEn } = await import('../src/i18n/messages_en.ts')
const { messagesZh } = await import('../src/i18n/messages_zh.ts')

// 1. i18n keys parity for E5a customization, admin ecosystem, and config catalog
for (const key of [
  'ies.result.evaluator_retry_btn',
  'ies.finance.cat_id',
  'ies.finance.cat_vat_rate',
  'ies.finance.cat_kind_operating',
  'ies.finance.cat_kind_capital',
  'ies.generator.milp',
]) {
  assert.ok(messagesZh[key], `missing zh key ${key}`)
  assert.ok(messagesEn[key], `missing en key ${key}`)
}
for (const key of [
  'ies.eco.detail_btn',
  'ies.eco.detail_tab_overview',
  'ies.eco.detail_tab_changelog',
  'ies.eco.detail_tab_specs',
  'ies.eco.page_title',
  'ies.eco.tab_mine',
  'ies.eco.tab_market',
  'ies.eco.state_remote',
  'ies.eco.state_local_uninstalled',
  'ies.eco.state_local_installed',
  'ies.eco.market_load_error',
  'ies.eco.market_section_label',
  'ies.eco.filter_category',
  'ies.eco.filter_tier',
  'ies.eco.filter_carrier',
  'ies.eco.filter_has_econ',
  'ies.eco.filter_state',
  'ies.eco.detail_eq_expr',
  'ies.eco.detail_eq_domain',
  'ies.eco.detail_eq_desc',
  'ies.eco.section_models',
  'ies.eco.section_plugins',
  'ies.eco.filter_plugin_kind',
  'ies.eco.catalog_empty_models',
  'ies.eco.catalog_empty_plugins',
  'ies.eco.maintainer',
  'ies.eco.maintainer_hint',
  'ies.eco.submit_market_btn',
  'ies.eco.submit_email_notice',
  'ies.eco.submit_email_consent',
  'ies.eco.submit_pr_updated',
  'ies.admin_eco.approve',
  'ies.admin_eco.reject',
  'ies.admin_eco.uninstall_cleanup',
  'ies.admin_eco.uninstall_in_use',
  'ies.config_eco.title',
  'ies.config_eco.add_evaluator',
  'ies.eco.detail_specs_math_model',
  'ies.eco.math_problem_type',
  'ies.eco.math_supported_problem_types',
  'ies.eco.math_required_caps',
  'ies.eco.math_conditional_caps',
  'ies.eco.math_supported_caps',
  'ies.eco.math_conditional_note',
  'ies.config_eco.math_compatible',
  'ies.config_eco.math_incompatible_contract',
  'ies.config_eco.math_incompatible_model',
  'ies.config_eco.math_conditional_warn',
]) {
  assert.ok(PAGE_MESSAGES_ZH[key], `missing zh pageMessage ${key}`)
  assert.ok(PAGE_MESSAGES_EN[key], `missing en pageMessage ${key}`)
  assert.notEqual(pt(key), key)
  const zhVars = [...PAGE_MESSAGES_ZH[key].matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort()
  const enVars = [...PAGE_MESSAGES_EN[key].matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort()
  assert.deepEqual(zhVars, enVars, `i18n placeholder mismatch for ${key}`)
}

// 2. resolveArtifactLifecycleStatus covers approval_status x install_status
assert.equal(resolveArtifactLifecycleStatus({ approval_status: 'pending', install_status: 'building' }), 'pending_approval')
assert.equal(resolveArtifactLifecycleStatus({ approval_status: 'rejected', install_status: 'ready' }), 'rejected')
assert.equal(resolveArtifactLifecycleStatus({ approval_status: 'approved', install_status: 'building' }), 'building')
assert.equal(resolveArtifactLifecycleStatus({ approval_status: 'approved', install_status: 'testing' }), 'building')
assert.equal(resolveArtifactLifecycleStatus({ approval_status: 'approved', install_status: 'build_failed' }), 'build_failed')
assert.equal(resolveArtifactLifecycleStatus({ approval_status: 'approved', install_status: 'disabled' }), 'disabled')
assert.equal(resolveArtifactLifecycleStatus({ approval_status: 'approved', install_status: 'ready' }), 'ready')

// 3. mergeCatalogEntries handles local-only mode vs online three-state catalog without duplicates
{
  const localArtifacts = [
    {
      id: 1,
      kind: 'evaluator',
      stable_id: 'acme.carbon',
      version: '1.0.0',
      source_origin: 'market',
      approval_status: 'approved',
      install_status: 'ready',
      enabled: true,
      installed: true,
      sha256: 'a'.repeat(64),
      metadata: { names: { 'zh-CN': '碳排放评价', 'en-US': 'Carbon Eval' } },
      diagnostics: null,
      created_at: '2026-11-28T00:00:00Z',
    },
    {
      id: 2,
      kind: 'device_model',
      stable_id: 'acme.chiller',
      version: '2',
      source_origin: 'local_upload',
      approval_status: 'approved',
      install_status: 'ready',
      enabled: false,
      installed: false,
      sha256: 'b'.repeat(64),
      metadata: {
        names: { 'zh-CN': '冷水机', 'en-US': 'Chiller' },
        device_summary: { tags: ['hvac', 'cooling'] },
      },
      diagnostics: null,
      created_at: '2026-11-28T00:00:00Z',
    },
    {
      id: 3,
      kind: 'solver',
      stable_id: 'acme.pending',
      version: '0.1.0',
      source_origin: 'local_upload',
      approval_status: 'pending',
      install_status: 'ready',
      enabled: false,
      installed: false,
      sha256: 'c'.repeat(64),
      metadata: {},
      diagnostics: null,
      created_at: '2026-11-28T00:00:00Z',
    },
  ]

  const marketItems = [
    {
      id: 'acme.carbon',
      kind: 'evaluator',
      version: '1.0.0',
      name: { zh_cn: '碳排放评价', en_us: 'Carbon Eval' },
      description: 'Remote carbon evaluator v1.0.0',
      publisher: 'acme',
      maintainer_email: 'maintainer@acme.org',
      license: 'MIT',
      compatibility: { sdk: '>=1.0.0' },
      consumes: ['solution'],
      produces: ['report'],
      sha256: 'd'.repeat(64),
      size_bytes: 2048,
      member_state: 'remote',
      update_available: false,
    },
    {
      id: 'acme.carbon',
      kind: 'evaluator',
      version: '1.1.0',
      name: { zh_cn: '碳排放评价', en_us: 'Carbon Eval' },
      description: 'Remote carbon evaluator',
      publisher: 'acme',
      maintainer_email: 'maintainer-v11@acme.org',
      license: 'MIT',
      compatibility: { sdk: '>=1.0.0' },
      consumes: ['solution'],
      produces: ['report'],
      sha256: 'd'.repeat(64),
      size_bytes: 2048,
      member_state: 'remote',
      update_available: true,
    },
    {
      id: 'acme.wind',
      kind: "data_generator",
      version: '1.2.0',
      name: { zh_cn: '风电序列生成', en_us: 'Wind Data Generator' },
      description: 'Wind forecasting old',
      publisher: 'acme',
      license: 'Apache-2.0',
      compatibility: {},
      consumes: [],
      produces: ['wind_cf'],
      sha256: 'f'.repeat(64),
      size_bytes: 900,
      member_state: 'remote',
      update_available: false,
    },
    {
      id: 'acme.wind',
      kind: "data_generator",
      version: '1.10.0',
      name: { zh_cn: '风电序列生成', en_us: 'Wind Data Generator' },
      description: 'Wind forecasting',
      publisher: 'acme',
      license: 'Apache-2.0',
      compatibility: {},
      consumes: [],
      produces: ['wind_cf'],
      sha256: 'e'.repeat(64),
      size_bytes: 1024,
      member_state: 'remote',
      update_available: false,
    },
    {
      id: 'acme.device.boiler',
      kind: 'device_model',
      revision: 1,
      name: { zh_cn: '锅炉', en_us: 'Boiler' },
      description: 'Old boiler',
      publisher: 'acme',
      license: 'MIT',
      compatibility: {},
      consumes: [],
      produces: [],
      sha256: '1'.repeat(64),
      size_bytes: 512,
      member_state: 'remote',
      update_available: false,
    },
    {
      id: 'acme.device.boiler',
      kind: 'device_model',
      revision: 3,
      name: { zh_cn: '锅炉', en_us: 'Boiler' },
      description: 'Latest boiler',
      publisher: 'acme',
      license: 'MIT',
      compatibility: {},
      consumes: [],
      produces: [],
      sha256: '2'.repeat(64),
      size_bytes: 600,
      member_state: 'remote',
      update_available: false,
    },
  ]

  const localOnly = mergeCatalogEntries({ localArtifacts, marketItems, marketMode: 'local' })
  assert.equal(localOnly.length, 2, 'pending and remote-only entries excluded in local mode')
  assert.equal(localOnly[0].memberState, 'local_installed')
  assert.equal(localOnly[1].memberState, 'local_uninstalled')
  assert.equal(localOnly[1].versionOrRevision, 'r2')

  const onlineMerged = mergeCatalogEntries({ localArtifacts, marketItems, marketMode: 'online' })
  assert.equal(onlineMerged.length, 4, 'historical remote versions must collapse before merge')
  const byId = Object.fromEntries(onlineMerged.map((e) => [e.id, e]))
  assert.equal(byId['acme.carbon'].memberState, 'local_installed')
  assert.equal(byId['acme.carbon'].maintainerEmail, 'maintainer@acme.org')
  assert.equal(byId['acme.carbon'].updateAvailable, true)
  assert.equal(byId['acme.wind'].memberState, 'remote')
  assert.equal(byId['acme.wind'].maintainerEmail, null)
  assert.equal(byId['acme.wind'].versionOrRevision, '1.10.0', 'semver collapse must pick 1.10.0 over 1.2.0')
  assert.equal(byId['acme.device.boiler'].versionOrRevision, 'r3', 'revision collapse must pick r3 over r1')
  assert.equal(byId['acme.chiller'].memberState, 'local_uninstalled')
  assert.deepEqual(byId['acme.chiller'].tags, ['hvac', 'cooling'])

  // Unready / disabled local rows must NOT override remote member_state to local_installed/local_uninstalled
  for (const [label, patch] of [
    ['pending', { approval_status: 'pending', install_status: 'ready', installed: false }],
    ['building', { approval_status: 'approved', install_status: 'building', installed: false }],
    ['build_failed', { approval_status: 'approved', install_status: 'build_failed', installed: false }],
    ['disabled', { approval_status: 'approved', install_status: 'disabled', installed: true }],
  ]) {
    const gated = mergeCatalogEntries({
      localArtifacts: [
        {
          id: 99,
          kind: "data_generator",
          stable_id: 'acme.wind',
          version: '1.10.0',
          source_origin: 'market',
          ...patch,
          enabled: false,
          sha256: 'e'.repeat(64),
          metadata: {},
          diagnostics: null,
          created_at: '2026-11-28T00:00:00Z',
        },
      ],
      marketItems,
      marketMode: 'online',
    })
    const wind = gated.find((e) => e.id === 'acme.wind')
    assert.ok(wind, `${label} entry should still appear via market index`)
    assert.equal(wind.memberState, 'remote', `${label} local state must not promote memberState`)
    assert.ok(wind.localArtifact, `${label} localArtifact metadata should stay attached for lifecycle badge`)
  }
}

// 4. Two-way device YAML <-> basic form sync preserves equations & inputs
{
  const srcYaml = `schema: ies.device-model
schema_version: "1.0.0"
device:
  id: demo-boiler
  names:
    zh-CN: 示例锅炉
    en-US: Demo Boiler
inputs:
  properties:
    cap_kw:
      value:
        type: number
properties:
  efficiency:
    value: 0.92
    unit: "1"
    valid_range:
      minimum: 0.5
      maximum: 1.0
interfaces:
  heat_out:
    type: out
    carrier: heat
    unit: kW
  internal_flux:
    carrier: heat
    unit: kW
equations:
  variables:
    q_out:
      unit: kW
  relations:
    - "q_out == efficiency * fuel_in"
`
  const parsed = parseDeviceFormFromText(srcYaml)
  assert.equal(parsed.valid, true)
  assert.equal(parsed.deviceId, 'demo-boiler')
  assert.equal(parsed.nameZh, '示例锅炉')
  assert.equal(parsed.properties[0].value, '0.92')
  assert.equal(parsed.interfaces[0].carrier, 'heat')
  assert.equal(parsed.interfaces[1].type, 'blind', 'omitted interface type must normalize to blind')

  const updatedYaml = patchDeviceFormInText(srcYaml, {
    deviceId: 'demo-boiler-v2',
    nameZh: '燃气锅炉',
    nameEn: 'Gas Boiler',
    properties: [{ name: 'efficiency', value: '0.95', unit: '1', min: '0.5', max: '1' }],
    interfaces: [
      { name: 'heat_out', type: 'out', carrier: 'heat', unit: 'kW' },
      { name: 'gas_in', type: 'bidirectional', carrier: 'fuel_gas', unit: 'kW' },
      { name: 'hidden_bus', type: '', carrier: 'heat', unit: 'kW' },
    ],
  })
  assert.ok(updatedYaml.includes('q_out == efficiency * fuel_in'), 'equations must be preserved')
  assert.ok(updatedYaml.includes('cap_kw'), 'inputs must be preserved')
  const reparsed = parseDeviceFormFromText(updatedYaml)
  assert.equal(reparsed.deviceId, 'demo-boiler-v2')
  assert.equal(reparsed.properties[0].value, '0.95')
  assert.equal(reparsed.interfaces.length, 3)
  assert.equal(reparsed.interfaces[1].type, 'bidirectional')
  assert.equal(reparsed.interfaces[2].type, 'blind')
}

// 4a. Display defaults must not materialize on partial edits. Compare YAML values, not form strings.
{
  const source = `schema: ies.device-model
schema_version: 1.0.0
device:
  id: acme.device.load
  names: {zh-CN: 负荷, en-US: Load}
  category: load
properties:
  code: {value: "001", unit: "1"}
  flag: {value: "true", unit: "1"}
  power: {value: 10, unit: kW, valid_range: {minimum: 0}}
interfaces:
  draw: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: {property_ref: power}}}
equations: {variables: {}, relations: []}
`
  const form = parseDeviceFormFromText(source)
  assert.equal(form.tier, 'generic')
  const renamed = patchDeviceFormInText(source, { nameZh: '新负荷' })
  const expected = parseYaml(source)
  expected.device.names['zh-CN'] = '新负荷'
  assert.deepEqual(parseYaml(renamed), expected)
  assert.equal(parseDeviceFormFromText(patchDeviceFormInText(renamed, { tier: 'specialized' })).tier, 'specialized')

  const properties = form.properties.map(row => row.name === 'power' ? { ...row, value: '20' } : row)
  expected.properties.power.value = 20
  assert.deepEqual(parseYaml(patchDeviceFormInText(renamed, { properties })), expected)
  const full = parseYaml(patchDeviceFormInText(source, { ...form, properties }))
  assert.deepEqual(full.properties, expected.properties)
  assert.deepEqual(full.interfaces, expected.interfaces)

  const renamedRows = form.properties.map(row => ({ ...row, name: 'new_' + row.name, previousName: row.name }))
  const original = parseYaml(source).properties
  assert.deepEqual(parseYaml(patchDeviceFormInText(source, { properties: renamedRows })).properties, {
    new_code: original.code, new_flag: original.flag, new_power: original.power,
  })
}

// 5. formatArtifactDiagnostics
assert.equal(formatArtifactDiagnostics(null), null)
assert.equal(formatArtifactDiagnostics({ rejected_reason: 'Unsafe AST import' }), 'Unsafe AST import')
assert.equal(formatArtifactDiagnostics({ error: 'pip failed' }), 'pip failed')
assert.equal(formatArtifactDiagnostics({ message: 'missing manifest' }), 'missing manifest')

// 6. extractSchemaFields + coerceSchemaFieldValue
{
  const schema = {
    type: 'object',
    required: ['alpha'],
    properties: {
      alpha: { type: 'number', title: 'Alpha', default: 0.5 },
      retries: { type: 'integer', default: 3 },
      strict: { type: 'boolean', default: false },
      mode: { type: 'string', enum: ['fast', 'exact'] },
    },
  }
  const fields = extractSchemaFields(schema)
  assert.equal(fields.length, 4)
  assert.equal(fields[0].required, true)
  assert.deepEqual(fields[3].enumValues, ['fast', 'exact'])
  assert.equal(coerceSchemaFieldValue(fields[0], '1.25'), 1.25)
  assert.equal(coerceSchemaFieldValue(fields[0], ''), undefined)
  assert.equal(coerceSchemaFieldValue(fields[1], '4'), 4)
  assert.equal(coerceSchemaFieldValue(fields[2], true), true)
  assert.equal(coerceSchemaFieldValue(fields[2], false), false)
  assert.equal(coerceSchemaFieldValue(fields[3], 'exact'), 'exact')
}

{
  const mode = { description: { 'zh-CN': '配置加速策略' } }
  const threshold = { description: { 'en-US': 'Minimum bound' } }
  const fields = extractSchemaFields({
    properties: {
      acceleration: { type: 'object', properties: { mode: { type: 'string', engineering_semantics: mode } } },
      limits: { type: 'array', items: { properties: { threshold: { engineering_semantics: threshold } } } },
    },
  })
  assert.deepEqual(fields, [
    { name: 'acceleration', type: 'json', guidance: [{ path: 'acceleration.mode', semantics: mode }] },
    { name: 'limits', type: 'json', guidance: [{ path: 'limits[].threshold', semantics: threshold }] },
  ])
}

// 8. pickLocalizedDoc prefers active locale and falls back explicitly
{
  const docs = {
    readme_en: '# Overview EN',
    readme_zh: '# 功能介绍 ZH',
    changelog_en: '## 1.0.0 EN',
  }
  assert.deepEqual(pickLocalizedDoc(docs, 'readme', 'zh'), {
    content: '# 功能介绍 ZH',
    fallbackLocale: null,
  })
  assert.deepEqual(pickLocalizedDoc(docs, 'readme', 'en'), {
    content: '# Overview EN',
    fallbackLocale: null,
  })
  assert.deepEqual(pickLocalizedDoc(docs, 'changelog', 'zh'), {
    content: '## 1.0.0 EN',
    fallbackLocale: 'en',
  })
  assert.deepEqual(pickLocalizedDoc({}, 'changelog', 'en'), {
    content: null,
    fallbackLocale: null,
  })
}

// 9. P1-01 regression: local r1 with newer remote r3 must NOT mix r3 metadata/docs onto r1
{
  const mergedVersionCheck = mergeCatalogEntries({
    localArtifacts: [
      {
        id: 10,
        kind: 'device_model',
        stable_id: 'acme.device.boiler',
        version: '1',
        ref: 'acme.device.boiler@1',
        source_origin: 'offline_import',
        approval_status: 'approved',
        install_status: 'ready',
        uploaded_by: 1,
        approved_by: 1,
        approved_at: null,
        object_id: 'o1',
        metadata: { names: { 'zh-CN': '本地锅炉 r1', 'en-US': 'Local Boiler r1' }, license: 'BSD-3-Clause' },
        image_ref: null,
        diagnostics: null,
        installed: true,
        enabled: true,
        created_at: null,
        updated_at: null,
      },
    ],
    marketItems: [
      {
        id: 'acme.device.boiler',
        kind: 'device_model',
        revision: 3,
        name: { zh_cn: '远端锅炉 r3', en_us: 'Remote Boiler r3' },
        description: 'Remote r3 description that must not leak to r1',
        publisher: 'acme',
        maintainer_email: 'r3@acme.test',
        license: 'MIT',
        compatibility: { pies: '>=1.9.0,<3.0.0' },
        sha256: 'a'.repeat(64),
        size_bytes: 512,
        readme_url: 'https://mkt.test/r3/README.md',
        media: [{ path: 'assets/overview.svg', url: 'https://mkt.test/r3/overview.svg', media_type: 'image/svg+xml' }],
        member_state: 'local_installed',
        local_artifact_id: 10,
        local_version: '1',
        update_available: true,
      },
    ],
    marketMode: 'online',
  })
  const b = mergedVersionCheck[0]
  assert.equal(b.versionOrRevision, 'r1')
  assert.equal(b.remoteVersionOrRevision, 'r3')
  assert.equal(b.updateAvailable, true)
  assert.equal(b.displayNameZh, '本地锅炉 r1')
  assert.equal(b.displayNameEn, 'Local Boiler r1')
  assert.equal(b.publisher, null, 'must not leak remote r3 publisher to local r1 when r1 is absent remotely')
  assert.equal(b.maintainerEmail, null, 'must not leak remote r3 maintainerEmail to local r1 when r1 is absent remotely')
  assert.equal(b.license, 'BSD-3-Clause')
  assert.equal(b.description, '', 'must not attach r3 description to local r1 when r1 is absent remotely')
  assert.equal(b.readmeUrl, null, 'must not attach r3 readme to local r1')
  assert.deepEqual(b.media, [], 'must not attach r3 media to local r1')

  const emptyMetaCheck = mergeCatalogEntries({
    localArtifacts: [
      {
        id: 11,
        kind: 'device_model',
        stable_id: 'acme.device.pump',
        version: '1',
        ref: 'acme.device.pump@1',
        source_origin: 'offline_import',
        approval_status: 'approved',
        install_status: 'ready',
        uploaded_by: 1,
        approved_by: 1,
        approved_at: null,
        object_id: 'o2',
        metadata: {},
        image_ref: null,
        diagnostics: null,
        installed: true,
        enabled: true,
        created_at: null,
        updated_at: null,
      },
    ],
    marketItems: [
      {
        id: 'acme.device.pump',
        kind: 'device_model',
        revision: 3,
        name: { zh_cn: '远端水泵 r3', en_us: 'Remote Pump r3' },
        description: 'Remote pump r3',
        publisher: 'remote-pub',
        maintainer_email: 'pump-r3@acme.test',
        license: 'MIT',
        compatibility: {},
        sha256: 'b'.repeat(64),
        size_bytes: 256,
        member_state: 'local_installed',
        local_artifact_id: 11,
        local_version: '1',
        update_available: true,
      },
    ],
    marketMode: 'online',
  })
  const p = emptyMetaCheck[0]
  assert.equal(p.displayNameZh, 'acme.device.pump')
  assert.equal(p.displayNameEn, 'acme.device.pump')
  assert.equal(p.publisher, null)
  assert.equal(p.maintainerEmail, null)
}

// 4. 1.9.0 deviceSummary / inPalette / pinned 映射与新文案键完备性
{
  const v190Entries = mergeCatalogEntries({
    localArtifacts: [
      {
        id: 21,
        kind: 'device_model',
        stable_id: 'ies.device.pv',
        version: '3',
        ref: 'ies.device.pv@3',
        source_origin: 'offline_import',
        approval_status: 'approved',
        install_status: 'ready',
        uploaded_by: 1,
        approved_by: 1,
        approved_at: null,
        object_id: 'o3',
        metadata: {
          names: { 'zh-CN': '光伏', 'en-US': 'PV' },
          device_summary: {
            category: 'generation',
            tier: 'generic',
            tags: ['pv'],
            asset_origin: 'new',
            carriers: ['electricity'],
            ports: [{ id: 'electric_out', type: 'out', carrier: 'electricity', unit: 'kW' }],
            key_properties: [{ id: 'rated_capacity_kwp', value: 100, unit: 'kWp' }],
            has_economics: false,
            seed_datasets: [{ path: 'data/pv_seed.csv', kind: 'device_data', resolution: '1h', point_count: 24 }],
          },
        },
        image_ref: null,
        diagnostics: null,
        installed: true,
        enabled: true,
        in_palette: true,
        pinned: true,
        created_at: null,
        updated_at: null,
      },
    ],
    marketItems: [],
    marketMode: 'local',
  })
  assert.equal(v190Entries[0].inPalette, true)
  assert.equal(v190Entries[0].pinned, true)
  assert.equal(v190Entries[0].deviceSummary?.category, 'generation')
  assert.equal(v190Entries[0].deviceSummary?.seed_datasets?.length, 1)

  for (const key of [
    'ies.eco.export_zip',
    'ies.eco.pin',
    'ies.eco.palette_add',
    'ies.eco.validate_device_btn',
  ]) {
    assert.ok(PAGE_MESSAGES_ZH[key], `missing zh key ${key}`)
    assert.ok(PAGE_MESSAGES_EN[key], `missing en key ${key}`)
  }
}

// 8. mergeCatalogEntries prefers highest compatible market revision/version over incompatible higher ones
{
  const compatMerged = mergeCatalogEntries({
    localArtifacts: [
      {
        id: 201,
        kind: 'device_model',
        stable_id: 'acme.device.pump',
        version: '2',
        source_origin: 'market',
        approval_status: 'approved',
        install_status: 'ready',
        enabled: true,
        installed: true,
        metadata: { names: { 'zh-CN': '水泵', 'en-US': 'Pump' } },
        diagnostics: null,
        created_at: null,
      },
    ],
    marketItems: [
      {
        id: 'acme.device.pump',
        kind: 'device_model',
        revision: 4,
        version: '4',
        name: { zh_cn: '水泵', en_us: 'Pump' },
        description: 'Requires pIES 3.0',
        publisher: 'acme',
        license: 'MIT',
        compatibility: { pies: '>=3.0.0' },
        compatible: false,
        sha256: '4'.repeat(64),
        size_bytes: 1024,
        member_state: 'local_installed',
        local_artifact_id: 201,
        local_version: '2',
        update_available: false,
      },
      {
        id: 'acme.device.pump',
        kind: 'device_model',
        revision: 3,
        version: '3',
        name: { zh_cn: '水泵', en_us: 'Pump' },
        description: 'Compatible with pIES 2.0',
        publisher: 'acme',
        license: 'MIT',
        compatibility: { pies: '>=1.9.0,<3.0.0' },
        compatible: true,
        sha256: '3'.repeat(64),
        size_bytes: 1024,
        member_state: 'local_installed',
        local_artifact_id: 201,
        local_version: '2',
        update_available: true,
      },
      {
        id: 'acme.device.pump',
        kind: 'device_model',
        revision: 2,
        version: '2',
        name: { zh_cn: '水泵', en_us: 'Pump' },
        description: 'Installed r2',
        publisher: 'acme',
        license: 'MIT',
        compatibility: { pies: '>=1.9.0,<3.0.0' },
        compatible: true,
        sha256: '2'.repeat(64),
        size_bytes: 1024,
        member_state: 'local_installed',
        local_artifact_id: 201,
        local_version: '2',
        update_available: false,
      },
      {
        id: 'acme.device.future_only',
        kind: 'device_model',
        revision: 2,
        version: '2',
        name: { zh_cn: '未来设备', en_us: 'Future Device' },
        description: 'Only for pIES 3.0',
        publisher: 'acme',
        license: 'MIT',
        compatibility: { pies: '>=3.0.0' },
        compatible: false,
        sha256: '9'.repeat(64),
        size_bytes: 512,
        member_state: 'remote',
        local_artifact_id: null,
        local_version: null,
        update_available: false,
      },
    ],
    marketMode: 'online',
  })
  const pump = compatMerged.find((e) => e.id === 'acme.device.pump')
  assert.ok(pump)
  assert.equal(pump.remoteVersionOrRevision, 'r3')
  assert.equal(pump.updateAvailable, true)
  assert.equal(pump.compatible, true)

  const futureOnly = compatMerged.find((e) => e.id === 'acme.device.future_only')
  assert.ok(futureOnly)
  assert.equal(futureOnly.remoteVersionOrRevision, 'r2')
  assert.equal(futureOnly.compatible, false)
  assert.equal(futureOnly.updateAvailable, false)
}

// Nullable property value round-trip and clearing to null in DevicePackageWorkbench mappers
{
  const nullYaml = `schema: ies.device-model
schema_version: "1.0.0"
device:
  id: acme.device.null_form
  category: generation
  tier: generic
  names:
    zh-CN: 可空表单设备
    en-US: Nullable Form Device
asset_origin: new
properties:
  rated_capacity_kwp:
    value: null
    unit: kWp
    valid_range:
      minimum: 0
      maximum: null
  efficiency:
    value: 0.9
    unit: "1"
interfaces: {}
equations:
  variables: {}
  relations: []
`
  const parsedForm = parseDeviceFormFromText(nullYaml)
  assert.equal(parsedForm.valid, true)
  const capRow = parsedForm.properties.find((p) => p.name === 'rated_capacity_kwp')
  assert.ok(capRow)
  assert.equal(capRow.value, '', 'null property maps to empty input string')

  // Untouched round-trip preserves value: null
  const untouchedYaml = patchDeviceFormInText(nullYaml, parsedForm)
  const untouchedDoc = parseYaml(untouchedYaml)
  assert.equal(untouchedDoc.properties.rated_capacity_kwp.value, null)
  assert.equal(untouchedDoc.properties.efficiency.value, 0.9)

  // Clearing a numeric property to empty string or explicit "null" writes null; entering a number writes number
  const editedForm = {
    ...parsedForm,
    properties: parsedForm.properties.map((p) =>
      p.name === 'rated_capacity_kwp'
        ? { ...p, value: '250' }
        : p.name === 'efficiency'
          ? { ...p, value: '' }
          : p,
    ),
  }
  const editedDoc = parseYaml(patchDeviceFormInText(nullYaml, editedForm))
  assert.equal(editedDoc.properties.rated_capacity_kwp.value, 250)
  assert.equal(editedDoc.properties.efficiency.value, null)

  // Explicit "~" also clears to null
  const tildeForm = {
    ...parsedForm,
    properties: parsedForm.properties.map((p) =>
      p.name === 'efficiency' ? { ...p, value: '~' } : p,
    ),
  }
  const tildeDoc = parseYaml(patchDeviceFormInText(nullYaml, tildeForm))
  assert.equal(tildeDoc.properties.efficiency.value, null)
}

// 9. parseDeviceFormFromText / patchDeviceFormInText preserve, update, and clear property role + monthly predefined
{
  const roleYaml = `schema: ies.device-model
schema_version: "1.0.0"
device:
  id: acme.device.seasonal_hp
  names:
    zh-CN: 季节热泵
    en-US: Seasonal HP
  category: conversion
  tier: specialized
asset_origin: new
properties:
  rated_heat_kw:
    value: 500
    unit: kW
    role: sizing
  cop:
    value: 3.5
    unit: "1"
    role: technical
  t_ref:
    value: 20
    unit: "°C"
    role: constant
  legacy_param:
    value: 1
    unit: "1"
interfaces:
  t_amb:
    type: predefined
    carrier: heat
    unit: "°C"
equations:
  variables: {}
  relations: []
predefined_interfaces:
  t_amb:
    mode: monthly
    values: [-5, -2, 4, 12, 18, 24, 28, 27, 21, 14, 6, -1]
`
  const parsed = parseDeviceFormFromText(roleYaml)
  assert.equal(parsed.valid, true)
  const byName = Object.fromEntries(parsed.properties.map((p) => [p.name, p]))
  assert.equal(byName.rated_heat_kw.role, 'sizing')
  assert.equal(byName.cop.role, 'technical')
  assert.equal(byName.t_ref.role, 'constant')
  assert.equal('role' in byName.legacy_param, false)

  // Partial edit preserves roles and monthly predefined_interfaces
  const patchedName = patchDeviceFormInText(roleYaml, { nameEn: 'Seasonal Heat Pump' })
  const reparsedDoc = parseYaml(patchedName)
  assert.equal(reparsedDoc.properties.rated_heat_kw.role, 'sizing')
  assert.equal(reparsedDoc.properties.cop.role, 'technical')
  assert.equal(reparsedDoc.properties.t_ref.role, 'constant')
  assert.equal('role' in reparsedDoc.properties.legacy_param, false)
  assert.deepEqual(reparsedDoc.predefined_interfaces.t_amb, {
    mode: 'monthly',
    values: [-5, -2, 4, 12, 18, 24, 28, 27, 21, 14, 6, -1],
  })

  // Explicit role update and clear (role: undefined) updates and removes role from YAML
  const nextProps = parsed.properties.map((p) => {
    if (p.name === 'legacy_param') return { ...p, role: 'sizing' }
    if (p.name === 't_ref') return { ...p, role: undefined }
    return p
  })
  const patchedRoles = patchDeviceFormInText(roleYaml, { properties: nextProps })
  const roleDoc = parseYaml(patchedRoles)
  assert.equal(roleDoc.properties.legacy_param.role, 'sizing')
  assert.equal('role' in roleDoc.properties.t_ref, false)
  assert.equal(roleDoc.properties.rated_heat_kw.role, 'sizing')
}

// 10. 2.2.0 math_model compatibility helpers & mergeCatalogEntries projection / version isolation
{
  const genMm = {
    problem_type: 'milp',
    required_capabilities: ['linear_objective', 'linear_constraints', 'integer_vars', 'binary_vars'],
    conditional_capabilities: ['sos1'],
  }
  const highsMm = {
    supported_problem_types: ['lp', 'milp'],
    supported_capabilities: ['linear_objective', 'linear_constraints', 'integer_vars', 'binary_vars', 'sos1'],
  }
  const refSolverMm = {
    supported_problem_types: ['lp', 'milp'],
    supported_capabilities: ['linear_objective', 'linear_constraints', 'integer_vars', 'binary_vars'],
  }

  assert.equal(isGeneratorMathModel(genMm), true)
  assert.equal(isGeneratorMathModel(highsMm), false)
  assert.equal(isGeneratorMathModel(null), false)
  assert.equal(isSolverMathModel(highsMm), true)
  assert.equal(isSolverMathModel(genMm), false)
  assert.equal(isSolverMathModel(undefined), false)
  assert.equal(formatProblemTypeLabel(' milp '), 'MILP')

  // Continuous relaxation inclusion matches backend PROBLEM_TYPE_SUBSUMED_BY
  assert.deepEqual(Object.keys(PROBLEM_TYPE_SUBSUMED_BY).sort(), ['lp', 'nlp', 'qp', 'socp'])
  assert.equal(problemTypeSupported('lp', ['milp']), true)
  assert.equal(problemTypeSupported('qp', ['miqp']), true)
  assert.equal(problemTypeSupported('socp', ['misocp']), true)
  assert.equal(problemTypeSupported('nlp', ['minlp']), true)
  assert.equal(problemTypeSupported('milp', ['lp']), false)
  assert.equal(problemTypeSupported('miqp', ['qp']), false)
  assert.equal(problemTypeSupported('minlp', ['lp', 'milp']), false)

  // Layer 1 contract mismatch takes precedence over math_model
  assert.deepEqual(
    assessGeneratorSolverPair(
      { produces: ['ies.solver-bundle.nl@1.0.0'], math_model: genMm },
      { consumes: ['ies.solver-bundle.mps@1.0.0'], math_model: highsMm },
    ),
    {
      status: 'incompatible_contract',
      generatorProduces: ['ies.solver-bundle.nl@1.0.0'],
      solverConsumes: ['ies.solver-bundle.mps@1.0.0'],
    },
  )

  // Missing math_model on either side degrades gracefully to Layer 1 compatible with checkedMathModel=false
  assert.deepEqual(
    assessGeneratorSolverPair(
      { produces: ['ies.solver-bundle.mps@1.0.0'], math_model: null },
      { consumes: ['ies.solver-bundle.mps@1.0.0'], math_model: highsMm },
    ),
    { status: 'compatible', missingConditionalCapabilities: [], checkedMathModel: false },
  )

  // Official compatible pair (milp + highs with sos1)
  assert.deepEqual(
    assessGeneratorSolverPair(
      { produces: ['ies.solver-bundle.mps@1.0.0'], math_model: genMm },
      { consumes: ['ies.solver-bundle.mps@1.0.0'], math_model: highsMm },
    ),
    { status: 'compatible', missingConditionalCapabilities: [], checkedMathModel: true },
  )

  // Continuous relaxation compatible pair (lp generator + milp-only solver)
  assert.deepEqual(
    assessGeneratorSolverPair(
      {
        produces: ['ies.solver-bundle.mps@1.0.0'],
        math_model: { problem_type: 'lp', required_capabilities: ['linear_objective', 'linear_constraints'] },
      },
      {
        consumes: ['ies.solver-bundle.mps@1.0.0'],
        math_model: { supported_problem_types: ['milp'], supported_capabilities: ['linear_objective', 'linear_constraints', 'integer_vars'] },
      },
    ),
    { status: 'compatible', missingConditionalCapabilities: [], checkedMathModel: true },
  )

  // Conditional capability missing -> compatible with sorted non-blocking warning list
  assert.deepEqual(
    assessGeneratorSolverPair(
      {
        produces: ['ies.solver-bundle.mps@1.0.0'],
        math_model: { ...genMm, conditional_capabilities: ['sos2', 'sos1'] },
      },
      { consumes: ['ies.solver-bundle.mps@1.0.0'], math_model: refSolverMm },
    ),
    { status: 'compatible', missingConditionalCapabilities: ['sos1', 'sos2'], checkedMathModel: true },
  )

  // Incompatible problem type & missing required capabilities (sorted)
  assert.deepEqual(
    assessGeneratorSolverPair(
      {
        produces: ['ies.solver-bundle.mps@1.0.0'],
        math_model: {
          problem_type: 'minlp',
          required_capabilities: ['quadratic_objective', 'linear_objective', 'nonlinear_constraints'],
        },
      },
      { consumes: ['ies.solver-bundle.mps@1.0.0'], math_model: highsMm },
    ),
    {
      status: 'incompatible_math_model',
      problemType: 'minlp',
      supportedProblemTypes: ['lp', 'milp'],
      missingCapabilities: ['nonlinear_constraints', 'quadratic_objective'],
    },
  )

  // The displayed version owns the math_model, including when it has no declaration.
  const mathCatalog = {
    localArtifacts: [
      {
        id: 301,
        kind: 'generator',
        stable_id: 'ies.generator.milp',
        version: '1.0.0',
        source_origin: 'offline_import',
        approval_status: 'approved',
        install_status: 'ready',
        enabled: true,
        installed: true,
        metadata: { names: { 'zh-CN': '标准 MILP 生成器' }, math_model: genMm },
        diagnostics: null,
        created_at: null,
      },
      {
        id: 302,
        kind: 'solver',
        stable_id: 'ies.solver.highs',
        version: '1.16.2',
        source_origin: 'offline_import',
        approval_status: 'approved',
        install_status: 'ready',
        enabled: true,
        installed: true,
        metadata: { names: { 'zh-CN': 'HiGHS 1.16.2' } },
        diagnostics: null,
        created_at: null,
      },
    ],
    marketItems: [
      {
        id: 'ies.solver.highs',
        kind: 'solver',
        version: '1.16.3',
        name: { zh_cn: 'HiGHS 1.16.3', en_us: 'HiGHS 1.16.3' },
        description: 'HiGHS with math_model',
        publisher: 'ies',
        license: 'MIT',
        compatibility: { pies: '>=2.2.0,<3.0.0' },
        consumes: ['ies.solver-bundle.mps@1.0.0'],
        produces: ['ies.primal-solution@1.0.0'],
        math_model: highsMm,
        sha256: '1'.repeat(64),
        size_bytes: 1024,
        member_state: 'local_installed',
        local_artifact_id: 302,
        local_version: '1.16.2',
        update_available: true,
      },
      {
        id: 'ies.solver.highspy_ref',
        kind: 'solver',
        version: '1.2.0',
        name: { zh_cn: 'HiGHS 参考求解器', en_us: 'HiGHS Ref Solver' },
        description: 'Ref solver without sos1',
        publisher: 'ies',
        license: 'MIT',
        compatibility: { pies: '>=2.2.0,<3.0.0' },
        consumes: ['ies.solver-bundle.mps@1.0.0'],
        produces: ['ies.primal-solution@1.0.0'],
        math_model: refSolverMm,
        sha256: '2'.repeat(64),
        size_bytes: 1024,
        member_state: 'remote',
        update_available: false,
      },
    ],
    marketMode: 'online',
  }
  const mathMerged = mergeCatalogEntries(mathCatalog)
  const byKey = Object.fromEntries(mathMerged.map((e) => [e.key, e]))
  assert.deepEqual(byKey['generator:ies.generator.milp'].mathModel, genMm)
  assert.deepEqual(byKey['solver:ies.solver.highspy_ref'].mathModel, refSolverMm)
  assert.equal(
    byKey['solver:ies.solver.highs'].mathModel,
    null,
    'older installed local version without math_model must not inherit newer remote version math_model',
  )

  const [remoteOnly] = mergeCatalogEntries({
    marketMode: 'online',
    localArtifacts: [{
      ...mathCatalog.localArtifacts[1],
      stable_id: 'acme.solver.example',
      install_status: 'disabled',
      installed: false,
      enabled: false,
      metadata: { math_model: highsMm },
    }],
    marketItems: [{
      ...mathCatalog.marketItems[0],
      id: 'acme.solver.example',
      name: { en_us: 'Remote solver' },
      description: 'No declared math model',
      publisher: 'acme',
      member_state: 'remote',
      math_model: undefined,
    }],
  })
  assert.equal(remoteOnly.versionOrRevision, '1.16.3')
  assert.equal(remoteOnly.mathModel, null, 'remote version must not inherit disabled local capabilities')
}

console.log('ALL E5A ECOSYSTEM MAPPER CHECKS PASSED')
