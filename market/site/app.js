'use strict';

(() => {
  const KINDS = [
    'all',
    'device_model',
    'data_generator',
    'generator',
    'solver',
    'evaluator',
    'algorithm',
  ];

  const DEVICE_CATEGORIES = [
    'all',
    'boundary',
    'generation',
    'conversion',
    'storage',
    'load',
    'network',
  ];

  const MESSAGES = {
    zh_cn: {
      pageTitle: 'pIES Market — 公共模型与算法市场',
      subtitle: '独立静态公共设备模型与算法插件目录（只读离线包分发，零后端依赖）',
      navHome: 'pIES 官网',
      navHomeUrl: 'https://pies.maopao.fun/zh/',
      searchLabel: '搜索制品',
      searchPlaceholder: '按 ID、名称、说明、标签或发布者搜索…',
      retry: '重试',
      loading: '正在加载市场索引…',
      loadErrorTitle: '市场索引加载失败',
      loadErrorStatus: '请求 ./index.json 返回 HTTP {status}',
      loadErrorContract: '市场索引格式不符合 ies.market-index@1.0.0 契约',
      emptyCatalog: '当前市场暂无可用制品',
      emptyFiltered: '没有匹配当前筛选条件的制品',
      countText: '显示 {shown} / {total} 个制品',
      generatedAt: '索引生成时间：{time}',
      publisher: '发布者',
      maintainer: '维护者',
      maintainerHint: '联系维护者交流使用问题与改进建议',
      license: '许可证',
      compatibility: '兼容性',
      size: '文件大小',
      version: '版本 / 修订',
      copySha: '复制 SHA-256',
      copiedSha: '已复制',
      details: '查看详情',
      download: '下载离线包',
      consumes: '输入契约 (consumes)',
      produces: '输出契约 (produces)',
      none: '无',
      portsTitle: '端口规格',
      propsTitle: '关键技术参数',
      econTitle: '默认经济参数',
      seedsTitle: '自带初始数据序列',
      indicatorsTitle: '评价指标目录',
      summaryIndicators: '产出指标',
      colIndicatorId: '指标 ID',
      colLabel: '名称',
      mediaTitle: '设备配图与示意图',
      readmeTab: '说明文档 (README)',
      changelogTab: '更新日志 (CHANGELOG)',
      readmeTitle: '说明文档 (README)',
      changelogTitle: '更新日志 (CHANGELOG)',
      readmeLoading: '正在加载文档…',
      readmeNone: '该制品未提供对应文档文件。',
      readmeError: '文档加载失败：{reason}',
      close: '关闭',
      summaryPorts: '端口',
      summaryProps: '参数',
      summaryEconYes: '含默认经济参数',
      summarySeeds: '{count} 份示例数据',
      colName: '名称',
      colType: '类型/方向',
      colUnit: '单位',
      colValue: '默认值',
      colDetails: '明细',
      kinds: {
        all: '全部',
        device_model: '设备模型',
        data_generator: '数据生成器',
        generator: '求解包生成器',
        solver: '求解器',
        evaluator: '评价器',
        algorithm: '一体化算法',
      },
      categories: {
        all: '全部分类',
        boundary: '外部边界',
        generation: '能量生产',
        conversion: '能量转换',
        storage: '能量存储',
        load: '终端负荷',
        network: '传输网络',
      },
      tiers: {
        generic: '通用基础',
        specialized: '专有预制',
      },
      origins: {
        new: '新建 (new)',
        existing: '存量/边界 (existing)',
      },
    },
    en_us: {
      pageTitle: 'pIES Market — Public Models & Plugins',
      subtitle: 'Standalone static public catalog for device models and algorithm plugins (read-only offline packages, zero backend)',
      navHome: 'pIES Website',
      navHomeUrl: 'https://pies.maopao.fun/en/',
      searchLabel: 'Search artifacts',
      searchPlaceholder: 'Search by ID, name, description, tags, or publisher…',
      retry: 'Retry',
      loading: 'Loading market index…',
      loadErrorTitle: 'Failed to load market index',
      loadErrorStatus: 'Request to ./index.json returned HTTP {status}',
      loadErrorContract: 'Market index does not conform to ies.market-index@1.0.0 contract',
      emptyCatalog: 'No artifacts published in this market yet',
      emptyFiltered: 'No artifacts match the current filter',
      countText: 'Showing {shown} of {total} artifacts',
      generatedAt: 'Index generated: {time}',
      publisher: 'Publisher',
      maintainer: 'Maintainer',
      maintainerHint: 'Contact maintainer for questions or improvements',
      license: 'License',
      compatibility: 'Compatibility',
      size: 'Size',
      version: 'Version / Revision',
      copySha: 'Copy SHA-256',
      copiedSha: 'Copied',
      details: 'Details',
      download: 'Download package',
      consumes: 'Consumes',
      produces: 'Produces',
      none: 'None',
      portsTitle: 'Ports',
      propsTitle: 'Key Properties',
      econTitle: 'Default Economics',
      seedsTitle: 'Bundled Seed Datasets',
      indicatorsTitle: 'Declared Indicators',
      summaryIndicators: 'Indicators',
      colIndicatorId: 'Indicator ID',
      colLabel: 'Label',
      mediaTitle: 'Diagrams & Media',
      readmeTab: 'README',
      changelogTab: 'CHANGELOG',
      readmeTitle: 'README',
      changelogTitle: 'CHANGELOG',
      readmeLoading: 'Loading document…',
      readmeNone: 'No document provided for this artifact.',
      readmeError: 'Failed to load document: {reason}',
      close: 'Close',
      summaryPorts: 'Ports',
      summaryProps: 'Props',
      summaryEconYes: 'Default economics included',
      summarySeeds: '{count} seed dataset(s)',
      colName: 'ID',
      colType: 'Type',
      colUnit: 'Unit',
      colValue: 'Default',
      colDetails: 'Details',
      kinds: {
        all: 'All',
        device_model: 'Device Model',
        data_generator: 'Data Generator',
        generator: 'Bundle Generator',
        solver: 'Solver',
        evaluator: 'Evaluator',
        algorithm: 'Algorithm',
      },
      categories: {
        all: 'All Categories',
        boundary: 'Boundary',
        generation: 'Generation',
        conversion: 'Conversion',
        storage: 'Storage',
        load: 'Load',
        network: 'Network',
      },
      tiers: {
        generic: 'Generic',
        specialized: 'Specialized',
      },
      origins: {
        new: 'New',
        existing: 'Existing / Boundary',
      },
    },
  };

  const state = {
    lang: 'zh_cn',
    kind: 'all',
    deviceCategory: 'all',
    query: '',
    loading: true,
    error: null,
    index: null,
    activeArtifact: null,
    modalDocTab: 'readme',
    readmeAbort: null,
  };

  const dom = {
    subtitle: document.getElementById('brand-subtitle'),
    navHome: document.getElementById('nav-home'),
    langZh: document.getElementById('lang-zh'),
    langEn: document.getElementById('lang-en'),
    searchLabel: document.getElementById('search-label'),
    searchInput: document.getElementById('search-input'),
    kindFilters: document.getElementById('kind-filters'),
    deviceCatFilters: document.getElementById('device-category-filters'),
    catalogCount: document.getElementById('catalog-count'),
    catalogUpdated: document.getElementById('catalog-updated'),
    statusAlert: document.getElementById('status-alert'),
    statusAlertTitle: document.getElementById('status-alert-title'),
    statusAlertDetail: document.getElementById('status-alert-detail'),
    retryBtn: document.getElementById('retry-btn'),
    loadingBox: document.getElementById('loading-box'),
    emptyBox: document.getElementById('empty-box'),
    artifactGrid: document.getElementById('artifact-grid'),
    modal: document.getElementById('artifact-modal'),
    modalKind: document.getElementById('modal-kind'),
    modalTitle: document.getElementById('modal-title'),
    modalId: document.getElementById('modal-id'),
    modalDesc: document.getElementById('modal-desc'),
    modalMeta: document.getElementById('modal-meta'),
    modalMedia: document.getElementById('modal-media'),
    modalDeviceSummary: document.getElementById('modal-device-summary'),
    modalIndicators: document.getElementById('modal-indicators'),
    modalContracts: document.getElementById('modal-contracts'),
    modalConsumesTitle: document.getElementById('modal-consumes-title'),
    modalConsumesList: document.getElementById('modal-consumes-list'),
    modalProducesTitle: document.getElementById('modal-produces-title'),
    modalProducesList: document.getElementById('modal-produces-list'),
    modalShaValue: document.getElementById('modal-sha-value'),
    modalCopySha: document.getElementById('modal-copy-sha'),
    modalDocTabReadme: document.getElementById('modal-doc-tab-readme'),
    modalDocTabChangelog: document.getElementById('modal-doc-tab-changelog'),
    modalReadmeTitle: document.getElementById('modal-readme-title'),
    modalReadmeError: document.getElementById('modal-readme-error'),
    modalReadmeBody: document.getElementById('modal-readme-body'),
    modalDownload: document.getElementById('modal-download'),
    modalClose: document.getElementById('modal-close'),
  };

  function msg(key, vars) {
    const dict = MESSAGES[state.lang];
    let text = dict[key] ?? key;
    if (vars) {
      for (const [k, v] of Object.entries(vars)) {
        text = text.replace(`{${k}}`, String(v));
      }
    }
    return text;
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined) continue;
        if (k === 'className') node.className = String(v);
        else if (k === 'textContent') node.textContent = String(v);
        else if (k.startsWith('data-')) node.setAttribute(k, String(v));
        else node.setAttribute(k, String(v));
      }
    }
    if (children) {
      for (const child of children) {
        if (child !== null && child !== undefined) node.appendChild(child);
      }
    }
    return node;
  }

  function isSafeRelativeUrl(raw) {
    if (typeof raw !== 'string') return false;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith('/') || trimmed.includes('..') || trimmed.includes('\\')) return false;
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed)) return false;
    return true;
  }

  function formatBytes(bytes) {
    if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '—';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatCompatibility(compat) {
    if (!compat || typeof compat !== 'object') return '—';
    const parts = [];
    if (typeof compat.pies === 'string' && compat.pies) parts.push(`pIES ${compat.pies}`);
    return parts.length > 0 ? parts.join(' · ') : '—';
  }

  function localizedName(item) {
    const nameObj = item && item.name && typeof item.name === 'object' ? item.name : null;
    if (!nameObj) return String(item?.id ?? '');
    return (
      nameObj[state.lang] ||
      nameObj.zh_cn ||
      nameObj.en_us ||
      String(item.id ?? '')
    );
  }

  function localizedFieldLabel(obj, fallback) {
    if (obj && obj.label && typeof obj.label === 'object') {
      return obj.label[state.lang] || obj.label.zh_cn || obj.label.en_us || fallback;
    }
    return fallback;
  }

  function artifactVersionLabel(item) {
    if (item.kind === 'device_model') {
      return `r${item.revision ?? '?'}`;
    }
    return `v${item.version ?? '?'}`;
  }

  function downloadFilename(item) {
    if (typeof item.url !== 'string' || !item.url) return `${item.id || 'artifact'}`;
    const parts = item.url.split('/');
    return parts[parts.length - 1] || `${item.id}`;
  }

  function pickDocUrl(item, docTab) {
    if (docTab === 'changelog') {
      return state.lang === 'zh_cn'
        ? (item.changelog_zh_url || item.changelog_url || null)
        : (item.changelog_url || item.changelog_zh_url || null);
    }
    return state.lang === 'zh_cn'
      ? (item.readme_zh_url || item.readme_url || null)
      : (item.readme_url || item.readme_zh_url || null);
  }

  async function copySha(sha, btn) {
    if (!sha) return;
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(sha);
        copied = true;
      }
    } catch {
      copied = false;
    }
    if (copied && btn) {
      btn.textContent = msg('copiedSha');
      btn.classList.add('is-copied');
      window.setTimeout(() => {
        btn.textContent = msg('copySha');
        btn.classList.remove('is-copied');
      }, 1800);
    }
  }

  function filteredArtifacts() {
    const list = state.index?.artifacts ?? [];
    const q = state.query.trim().toLowerCase();
    return list.filter((item) => {
      if (state.kind !== 'all' && item.kind !== state.kind) return false;
      const ds = item.device_summary;
      if (state.kind === 'device_model' && state.deviceCategory !== 'all') {
        if (!ds || ds.category !== state.deviceCategory) return false;
      }
      if (!q) return true;
      const haystacks = [
        item.id,
        item.name?.zh_cn,
        item.name?.en_us,
        item.description,
        item.publisher,
        item.maintainer_email,
        ds?.category,
        ...(Array.isArray(ds?.carriers) ? ds.carriers : []),
        ...(Array.isArray(ds?.tags) ? ds.tags : []),
        ...(Array.isArray(item.indicators)
          ? item.indicators.flatMap((ind) => [ind?.id, ind?.label?.zh_cn, ind?.label?.en_us, ind?.unit])
          : []),
      ]
        .filter((v) => typeof v === 'string')
        .map((v) => v.toLowerCase());
      return haystacks.some((h) => h.includes(q));
    });
  }

  function renderFilterButtons() {
    dom.kindFilters.textContent = '';
    const labels = MESSAGES[state.lang].kinds;
    for (const kind of KINDS) {
      const btn = el('button', {
        type: 'button',
        className: 'market-btn market-filter-btn',
        'data-kind': kind,
        'aria-pressed': state.kind === kind ? 'true' : 'false',
        textContent: labels[kind],
      });
      btn.addEventListener('click', () => {
        state.kind = kind;
        if (kind !== 'device_model') state.deviceCategory = 'all';
        render();
      });
      dom.kindFilters.appendChild(btn);
    }

    dom.deviceCatFilters.textContent = '';
    if (state.kind === 'device_model') {
      dom.deviceCatFilters.hidden = false;
      const catLabels = MESSAGES[state.lang].categories;
      for (const cat of DEVICE_CATEGORIES) {
        const btn = el('button', {
          type: 'button',
          className: 'market-btn market-btn--sm market-filter-btn',
          'data-category': cat,
          'aria-pressed': state.deviceCategory === cat ? 'true' : 'false',
          textContent: catLabels[cat] ?? cat,
        });
        btn.addEventListener('click', () => {
          state.deviceCategory = cat;
          render();
        });
        dom.deviceCatFilters.appendChild(btn);
      }
    } else {
      dom.deviceCatFilters.hidden = true;
    }
  }

  function renderKvRow(label, value) {
    return [
      el('dt', { textContent: label }),
      el('dd', { textContent: value }),
    ];
  }

  function renderMaintainerRow(email) {
    if (typeof email !== 'string' || !email.trim()) return [];
    const cleaned = email.trim();
    return [
      el('dt', { textContent: msg('maintainer') }),
      el('dd', null, [
        el('a', {
          className: 'market-link',
          href: `mailto:${cleaned}`,
          title: msg('maintainerHint'),
          'data-testid': 'maintainer-email',
          textContent: cleaned,
        }),
      ]),
    ];
  }

  function collectRegionalEconBlocks(ds) {
    if (!ds || typeof ds !== 'object') return [];
    if (ds.regional_economics_summary && typeof ds.regional_economics_summary === 'object') {
      const entries = Object.entries(ds.regional_economics_summary)
        .filter(([, block]) => block && typeof block === 'object')
        .map(([region, summary]) => ({ region, summary }));
      if (entries.length > 0) return entries;
    }
    if (ds.economics_summary && typeof ds.economics_summary === 'object') {
      return [{ region: ds.economics_summary.quote_region || null, summary: ds.economics_summary }];
    }
    return [];
  }

  function formatEconSummaryLines(econSummary) {
    if (!econSummary || typeof econSummary !== 'object') return [];
    const parts = [];
    if (Array.isArray(econSummary.construction)) {
      for (const c of econSummary.construction) {
        if (c.fixed) parts.push(`${c.id}: ${c.fixed.value} ${c.fixed.unit}`);
        if (Array.isArray(c.linear)) {
          for (const l of c.linear) parts.push(`${l.property}: ${l.unit_cost.value} ${l.unit_cost.unit}`);
        }
      }
    }
    if (Array.isArray(econSummary.maintenance)) {
      for (const m of econSummary.maintenance) {
        if (m.unit_cost) parts.push(`${m.id}: ${m.unit_cost.value} ${m.unit_cost.unit}`);
      }
    }
    if (Array.isArray(econSummary.energy_tariffs)) {
      for (const tf of econSummary.energy_tariffs) {
        parts.push(`${tf.interface} (${tf.direction}): ${tf.value ? `${tf.value.value} ${tf.value.unit}` : tf.pricing_kind}`);
      }
    }
    return parts;
  }

  function renderArtifactCard(item) {
    const kindsDict = MESSAGES[state.lang].kinds;
    const ds = item.kind === 'device_model' ? item.device_summary : null;
    const card = el('article', {
      className: 'market-card',
      'data-artifact-id': item.id,
      'data-kind': item.kind,
    });

    const badges = [
      el('span', { className: 'market-badge', textContent: kindsDict[item.kind] ?? item.kind }),
      el('span', {
        className: 'market-badge market-badge--neutral',
        textContent: artifactVersionLabel(item),
      }),
    ];
    if (ds?.category) {
      const catLabel = MESSAGES[state.lang].categories[ds.category] ?? ds.category;
      badges.push(el('span', { className: 'market-badge market-badge--neutral', textContent: catLabel }));
    }
    if (ds?.tier) {
      const tierLabel = MESSAGES[state.lang].tiers[ds.tier] ?? ds.tier;
      badges.push(el('span', { className: 'market-badge market-badge--neutral', textContent: tierLabel }));
    }

    const head = el('div', { className: 'market-card__head' }, [
      el('div', null, [
        el('h2', { className: 'market-card__title', textContent: localizedName(item) }),
        el('code', { className: 'market-code', textContent: item.id }),
      ]),
      el('div', { className: 'market-card__badges' }, badges),
    ]);

    card.appendChild(head);

    // 首图预览条（仅安全相对路径）
    if (Array.isArray(item.media) && item.media.length > 0 && isSafeRelativeUrl(item.media[0].url)) {
      const firstMedia = item.media[0];
      const cap = (firstMedia.caption && (firstMedia.caption[state.lang] || firstMedia.caption.zh_cn || firstMedia.caption.en_us)) || localizedName(item);
      card.appendChild(
        el('div', { className: 'market-card__media' }, [
          el('img', {
            src: firstMedia.url,
            alt: cap,
            loading: 'lazy',
          }),
        ]),
      );
    }

    card.appendChild(el('p', { className: 'market-card__desc', textContent: item.description ?? '' }));

    if (ds) {
      const summaryLines = [];
      if (Array.isArray(ds.ports) && ds.ports.length > 0) {
        const portsStr = ds.ports.map((p) => `${p.id}(${p.type}:${p.carrier})`).join(', ');
        summaryLines.push(el('div', null, [
          el('strong', { textContent: `${msg('summaryPorts')}：` }),
          el('span', { textContent: portsStr }),
        ]));
      }
      if (Array.isArray(ds.key_properties) && ds.key_properties.length > 0) {
        const propsStr = ds.key_properties.slice(0, 3).map((p) => `${p.id}=${p.value ?? ''}${p.unit ? p.unit : ''}`).join(', ');
        summaryLines.push(el('div', null, [
          el('strong', { textContent: `${msg('summaryProps')}：` }),
          el('span', { textContent: propsStr }),
        ]));
      }
      const tagRow = el('div', { className: 'market-tags' });
      if (ds.has_economics) {
        if (Array.isArray(ds.supported_regions) && ds.supported_regions.length > 0) {
          for (const rCode of ds.supported_regions) {
            tagRow.appendChild(
              el('span', { className: 'market-badge market-badge--neutral', textContent: String(rCode) }),
            );
          }
        }
        const blocks = collectRegionalEconBlocks(ds);
        const primary = blocks[0] ?? null;
        const econParts = primary ? formatEconSummaryLines(primary.summary) : [];
        const prefix = blocks.length > 1 && primary?.region ? `[${primary.region}] ` : '';
        tagRow.appendChild(
          el('span', {
            className: 'market-badge',
            textContent: econParts.length > 0 ? `${prefix}${econParts.slice(0, 2).join(' · ')}` : msg('summaryEconYes'),
          }),
        );
      }
      if (Array.isArray(ds.seed_datasets) && ds.seed_datasets.length > 0) {
        tagRow.appendChild(
          el('span', {
            className: 'market-badge market-badge--neutral',
            textContent: msg('summarySeeds', { count: ds.seed_datasets.length }),
          }),
        );
      }
      if (tagRow.childNodes.length > 0) summaryLines.push(tagRow);
      if (summaryLines.length > 0) {
        card.appendChild(el('div', { className: 'market-card__summary', 'data-testid': 'card-device-summary' }, summaryLines));
      }
    }

    if (item.kind === 'evaluator' && Array.isArray(item.indicators) && item.indicators.length > 0) {
      const indNames = item.indicators
        .slice(0, 3)
        .map((ind) => `${localizedFieldLabel(ind, ind.id)} (${ind.unit})`)
        .join(' · ');
      const suffix = item.indicators.length > 3 ? ` +${item.indicators.length - 3}` : '';
      card.appendChild(
        el('div', { className: 'market-card__summary', 'data-testid': 'card-indicators-summary' }, [
          el('div', null, [
            el('strong', { textContent: `${msg('summaryIndicators')}：` }),
            el('span', { textContent: `${indNames}${suffix}` }),
          ]),
        ]),
      );
    }

    const kv = el('dl', { className: 'market-kv' }, [
      ...renderKvRow(msg('publisher'), item.publisher ?? '—'),
      ...renderMaintainerRow(item.maintainer_email),
      ...renderKvRow(msg('license'), item.license ?? '—'),
      ...renderKvRow(msg('compatibility'), formatCompatibility(item.compatibility)),
      ...renderKvRow(msg('size'), formatBytes(item.size_bytes)),
    ]);

    const copyBtn = el('button', {
      type: 'button',
      className: 'market-btn market-btn--secondary market-btn--sm',
      'data-action': 'copy-sha',
      textContent: msg('copySha'),
    });
    copyBtn.addEventListener('click', () => {
      void copySha(item.sha256, copyBtn);
    });

    const shaRow = el('div', { className: 'market-sha-row' }, [
      el('code', {
        className: 'market-code',
        title: item.sha256 ?? '',
        'data-testid': 'card-sha256',
        textContent: item.sha256 ?? '',
      }),
      copyBtn,
    ]);

    const detailsBtn = el('button', {
      type: 'button',
      className: 'market-btn market-btn--secondary',
      'data-action': 'details',
      textContent: msg('details'),
    });
    detailsBtn.addEventListener('click', () => {
      openDetailModal(item);
    });

    const actions = el('div', { className: 'market-card__actions' }, [detailsBtn]);
    if (typeof item.url === 'string' && item.url && isSafeRelativeUrl(item.url)) {
      const dl = el('a', {
        className: 'market-btn market-btn--primary',
        href: item.url,
        download: downloadFilename(item),
        'data-action': 'download',
        textContent: msg('download'),
      });
      actions.appendChild(dl);
    }

    card.appendChild(kv);
    card.appendChild(shaRow);
    card.appendChild(actions);
    return card;
  }

  function renderContractTags(container, list) {
    container.textContent = '';
    if (!Array.isArray(list) || list.length === 0) {
      container.appendChild(
        el('span', { className: 'market-badge market-badge--neutral', textContent: msg('none') }),
      );
      return;
    }
    for (const ref of list) {
      container.appendChild(el('code', { className: 'market-badge market-badge--neutral market-code', textContent: String(ref) }));
    }
  }

  function renderSpecTable(titleText, headers, rows) {
    const table = el('table', { className: 'market-spec-table' }, [
      el('thead', null, [
        el('tr', null, headers.map((h) => el('th', { textContent: h }))),
      ]),
      el('tbody', null, rows.map((cells) =>
        el('tr', null, cells.map((c) => el('td', { textContent: c }))),
      )),
    ]);
    return el('div', null, [
      el('h3', { className: 'market-modal__subhead', textContent: titleText }),
      table,
    ]);
  }

  function renderModalMediaGallery(item) {
    dom.modalMedia.textContent = '';
    const safeMedia = Array.isArray(item.media)
      ? item.media.filter((m) => m && isSafeRelativeUrl(m.url))
      : [];
    if (safeMedia.length === 0) {
      dom.modalMedia.hidden = true;
      return;
    }
    dom.modalMedia.hidden = false;
    for (const m of safeMedia) {
      const cap = (m.caption && (m.caption[state.lang] || m.caption.zh_cn || m.caption.en_us)) || m.url;
      dom.modalMedia.appendChild(
        el('figure', { className: 'market-media-item', style: 'margin:0' }, [
          el('img', { src: m.url, alt: cap }),
          el('figcaption', { className: 'market-media-item__cap', textContent: cap }),
        ]),
      );
    }
  }

  function renderModalDeviceSummary(item) {
    dom.modalDeviceSummary.textContent = '';
    const ds = item.kind === 'device_model' ? item.device_summary : null;
    if (!ds) {
      dom.modalDeviceSummary.hidden = true;
      return;
    }
    dom.modalDeviceSummary.hidden = false;

    if (Array.isArray(ds.ports) && ds.ports.length > 0) {
      dom.modalDeviceSummary.appendChild(
        renderSpecTable(
          msg('portsTitle'),
          [msg('colName'), msg('colType'), msg('colUnit'), msg('colDetails')],
          ds.ports.map((p) => [
            p.id,
            `${p.type} · ${p.carrier}`,
            p.unit ?? '—',
            localizedFieldLabel(p, p.id),
          ]),
        ),
      );
    }

    if (Array.isArray(ds.key_properties) && ds.key_properties.length > 0) {
      dom.modalDeviceSummary.appendChild(
        renderSpecTable(
          msg('propsTitle'),
          [msg('colName'), msg('colValue'), msg('colUnit'), msg('colDetails')],
          ds.key_properties.map((p) => [
            p.id,
            p.value !== undefined && p.value !== null ? String(p.value) : '—',
            p.unit ?? '—',
            localizedFieldLabel(p, p.id),
          ]),
        ),
      );
    }

    const econBlocks = collectRegionalEconBlocks(ds);
    const nonEmptyEconBlocks = econBlocks
      .map((blk) => ({ ...blk, lines: formatEconSummaryLines(blk.summary) }))
      .filter((blk) => blk.lines.length > 0 || blk.summary.currency || blk.summary.price_basis);
    if (nonEmptyEconBlocks.length > 0) {
      const econChildren = [
        el('h3', { className: 'market-modal__subhead', textContent: msg('econTitle') }),
      ];
      for (const blk of nonEmptyEconBlocks) {
        const metaParts = [
          blk.region ? String(blk.region) : null,
          blk.summary.currency ? String(blk.summary.currency) : null,
          blk.summary.price_basis ? String(blk.summary.price_basis) : null,
        ].filter(Boolean);
        if (metaParts.length > 0) {
          econChildren.push(
            el('div', { className: 'market-modal__econ-meta', style: 'font-size:0.85em;opacity:0.8;margin:6px 0 4px', textContent: metaParts.join(' · ') }),
          );
        }
        if (blk.lines.length > 0) {
          econChildren.push(
            el('div', { className: 'market-tags' }, blk.lines.map((line) =>
              el('span', { className: 'market-badge market-badge--neutral', textContent: line }),
            )),
          );
        }
      }
      dom.modalDeviceSummary.appendChild(el('div', null, econChildren));
    }

    if (Array.isArray(ds.seed_datasets) && ds.seed_datasets.length > 0) {
      dom.modalDeviceSummary.appendChild(
        renderSpecTable(
          msg('seedsTitle'),
          [msg('colName'), msg('colType'), msg('colDetails')],
          ds.seed_datasets.map((s) => [
            s.path,
            `${s.kind ?? '—'} · ${s.resolution ?? '—'}`,
            s.columns ? s.columns.map((c) => `${c.name}(${c.unit ?? ''})`).join(', ') : (s.unit ?? `${s.point_count ?? '—'}`),
          ]),
        ),
      );
    }
  }

  function renderModalContent(item) {
    const kindsDict = MESSAGES[state.lang].kinds;
    const ds = item.kind === 'device_model' ? item.device_summary : null;
    dom.modalKind.textContent = kindsDict[item.kind] ?? item.kind;
    dom.modalTitle.textContent = localizedName(item);
    dom.modalId.textContent = item.id ?? '';
    dom.modalDesc.textContent = item.description ?? '';
    dom.modalClose.setAttribute('aria-label', msg('close'));

    const metaRows = [
      ...renderKvRow(msg('version'), artifactVersionLabel(item)),
      ...renderKvRow(msg('publisher'), item.publisher ?? '—'),
      ...renderMaintainerRow(item.maintainer_email),
      ...renderKvRow(msg('license'), item.license ?? '—'),
      ...renderKvRow(msg('compatibility'), formatCompatibility(item.compatibility)),
      ...renderKvRow(msg('size'), `${formatBytes(item.size_bytes)} (${item.size_bytes ?? '—'} B)`),
    ];
    if (ds?.asset_origin) {
      const originLabel = MESSAGES[state.lang].origins[ds.asset_origin] ?? ds.asset_origin;
      metaRows.push(...renderKvRow('Asset Origin', originLabel));
    }
    dom.modalMeta.textContent = '';
    for (const node of metaRows) {
      dom.modalMeta.appendChild(node);
    }

    renderModalMediaGallery(item);
    renderModalDeviceSummary(item);

    dom.modalIndicators.textContent = '';
    if (item.kind === 'evaluator' && Array.isArray(item.indicators) && item.indicators.length > 0) {
      dom.modalIndicators.hidden = false;
      dom.modalIndicators.appendChild(
        renderSpecTable(
          msg('indicatorsTitle'),
          [msg('colIndicatorId'), msg('colLabel'), msg('colUnit')],
          item.indicators.map((ind) => [
            ind.id,
            localizedFieldLabel(ind, ind.id),
            ind.unit ?? '—',
          ]),
        ),
      );
    } else {
      dom.modalIndicators.hidden = true;
    }

    if (item.kind === 'device_model') {
      dom.modalContracts.hidden = true;
    } else {
      dom.modalContracts.hidden = false;
      dom.modalConsumesTitle.textContent = msg('consumes');
      dom.modalProducesTitle.textContent = msg('produces');
      renderContractTags(dom.modalConsumesList, item.consumes);
      renderContractTags(dom.modalProducesList, item.produces);
    }

    dom.modalShaValue.textContent = item.sha256 ?? '';
    dom.modalCopySha.textContent = msg('copySha');
    dom.modalCopySha.classList.remove('is-copied');

    if (typeof item.url === 'string' && item.url && isSafeRelativeUrl(item.url)) {
      dom.modalDownload.href = item.url;
      dom.modalDownload.setAttribute('download', downloadFilename(item));
      dom.modalDownload.hidden = false;
      dom.modalDownload.textContent = msg('download');
    } else {
      dom.modalDownload.hidden = true;
    }

    dom.modalDocTabReadme.textContent = msg('readmeTab');
    dom.modalDocTabChangelog.textContent = msg('changelogTab');
    dom.modalDocTabReadme.setAttribute('aria-pressed', state.modalDocTab === 'readme' ? 'true' : 'false');
    dom.modalDocTabChangelog.setAttribute('aria-pressed', state.modalDocTab === 'changelog' ? 'true' : 'false');
    dom.modalReadmeTitle.textContent =
      state.modalDocTab === 'changelog' ? msg('changelogTitle') : msg('readmeTitle');
  }

  function loadModalActiveDocument(item) {
    if (state.readmeAbort) {
      state.readmeAbort.abort();
      state.readmeAbort = null;
    }
    dom.modalReadmeError.hidden = true;
    dom.modalReadmeError.textContent = '';

    const docUrl = pickDocUrl(item, state.modalDocTab);
    if (typeof docUrl !== 'string' || !docUrl || !isSafeRelativeUrl(docUrl)) {
      dom.modalReadmeBody.textContent = msg('readmeNone');
      return;
    }

    dom.modalReadmeBody.textContent = msg('readmeLoading');
    const controller = new AbortController();
    state.readmeAbort = controller;
    fetch(docUrl, { cache: 'no-store', signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        return res.text();
      })
      .then((text) => {
        if (state.activeArtifact !== item) return;
        // 严格使用 textContent，禁止 innerHTML 防止外部 Markdown 注入 XSS
        dom.modalReadmeBody.textContent = text;
      })
      .catch((err) => {
        if (controller.signal.aborted || state.activeArtifact !== item) return;
        dom.modalReadmeBody.textContent = '';
        dom.modalReadmeError.hidden = false;
        dom.modalReadmeError.textContent = msg('readmeError', {
          reason: err instanceof Error ? err.message : String(err),
        });
      });
  }

  function openDetailModal(item) {
    state.activeArtifact = item;
    state.modalDocTab = 'readme';
    renderModalContent(item);
    loadModalActiveDocument(item);

    if (typeof dom.modal.showModal === 'function') {
      if (!dom.modal.open) dom.modal.showModal();
    } else {
      dom.modal.setAttribute('open', '');
    }
  }

  function closeDetailModal() {
    if (state.readmeAbort) {
      state.readmeAbort.abort();
      state.readmeAbort = null;
    }
    state.activeArtifact = null;
    if (typeof dom.modal.close === 'function') {
      if (dom.modal.open) dom.modal.close();
    } else {
      dom.modal.removeAttribute('open');
    }
  }

  function render() {
    document.documentElement.lang = state.lang === 'zh_cn' ? 'zh-CN' : 'en-US';
    document.title = msg('pageTitle');
    dom.subtitle.textContent = msg('subtitle');
    if (dom.navHome) {
      dom.navHome.textContent = msg('navHome');
      dom.navHome.href = msg('navHomeUrl');
    }
    dom.langZh.setAttribute('aria-pressed', state.lang === 'zh_cn' ? 'true' : 'false');
    dom.langEn.setAttribute('aria-pressed', state.lang === 'en_us' ? 'true' : 'false');
    dom.searchLabel.textContent = msg('searchLabel');
    dom.searchInput.placeholder = msg('searchPlaceholder');
    dom.retryBtn.textContent = msg('retry');
    dom.loadingBox.textContent = msg('loading');

    renderFilterButtons();

    if (state.loading) {
      dom.loadingBox.hidden = false;
      dom.statusAlert.hidden = true;
      dom.emptyBox.hidden = true;
      dom.artifactGrid.textContent = '';
      dom.catalogCount.textContent = '';
      dom.catalogUpdated.textContent = '';
      return;
    }

    dom.loadingBox.hidden = true;

    if (state.error) {
      // 加载 ./index.json 失败时只展示显式错误告警，严禁降级为空列表
      dom.statusAlert.hidden = false;
      dom.statusAlertTitle.textContent = msg('loadErrorTitle');
      dom.statusAlertDetail.textContent =
        state.error.type === 'http'
          ? msg('loadErrorStatus', { status: state.error.status })
          : state.error.type === 'contract'
            ? msg('loadErrorContract')
            : state.error.message;
      dom.emptyBox.hidden = true;
      dom.artifactGrid.textContent = '';
      dom.catalogCount.textContent = '';
      dom.catalogUpdated.textContent = '';
      return;
    }

    dom.statusAlert.hidden = true;
    const all = state.index?.artifacts ?? [];
    const items = filteredArtifacts();

    dom.catalogCount.textContent = msg('countText', { shown: items.length, total: all.length });
    dom.catalogUpdated.textContent = state.index?.generated_at
      ? msg('generatedAt', { time: state.index.generated_at })
      : '';

    dom.artifactGrid.textContent = '';
    if (items.length === 0) {
      dom.emptyBox.hidden = false;
      dom.emptyBox.textContent = all.length === 0 ? msg('emptyCatalog') : msg('emptyFiltered');
    } else {
      dom.emptyBox.hidden = true;
      for (const item of items) {
        dom.artifactGrid.appendChild(renderArtifactCard(item));
      }
    }

    if (state.activeArtifact) {
      renderModalContent(state.activeArtifact);
    }
  }

  async function loadIndex() {
    state.loading = true;
    state.error = null;
    render();
    try {
      const res = await fetch('./index.json', { cache: 'no-store' });
      if (!res.ok) {
        state.error = { type: 'http', status: res.status };
        state.index = null;
        return;
      }
      const data = await res.json();
      if (
        !data ||
        typeof data !== 'object' ||
        data.schema !== 'ies.market-index' ||
        data.schema_version !== '1.0.0' ||
        !Array.isArray(data.artifacts)
      ) {
        state.error = { type: 'contract' };
        state.index = null;
        return;
      }
      state.index = data;
    } catch (err) {
      state.error = {
        type: 'network',
        message: err instanceof Error ? err.message : String(err),
      };
      state.index = null;
    } finally {
      state.loading = false;
      render();
    }
  }

  dom.langZh.addEventListener('click', () => {
    state.lang = 'zh_cn';
    render();
    if (state.activeArtifact) loadModalActiveDocument(state.activeArtifact);
  });
  dom.langEn.addEventListener('click', () => {
    state.lang = 'en_us';
    render();
    if (state.activeArtifact) loadModalActiveDocument(state.activeArtifact);
  });
  dom.searchInput.addEventListener('input', (ev) => {
    state.query = ev.target.value;
    render();
  });
  dom.retryBtn.addEventListener('click', () => {
    void loadIndex();
  });
  dom.modalDocTabReadme.addEventListener('click', () => {
    if (!state.activeArtifact) return;
    state.modalDocTab = 'readme';
    renderModalContent(state.activeArtifact);
    loadModalActiveDocument(state.activeArtifact);
  });
  dom.modalDocTabChangelog.addEventListener('click', () => {
    if (!state.activeArtifact) return;
    state.modalDocTab = 'changelog';
    renderModalContent(state.activeArtifact);
    loadModalActiveDocument(state.activeArtifact);
  });
  dom.modalClose.addEventListener('click', closeDetailModal);
  dom.modal.addEventListener('click', (ev) => {
    if (ev.target === dom.modal) closeDetailModal();
  });
  dom.modal.addEventListener('cancel', () => {
    closeDetailModal();
  });
  dom.modalCopySha.addEventListener('click', () => {
    if (state.activeArtifact) {
      void copySha(state.activeArtifact.sha256, dom.modalCopySha);
    }
  });

  void loadIndex();
})();
