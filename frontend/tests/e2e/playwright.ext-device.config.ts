// 外部设备安装、画布与计算全链验收。

import baseConfig from './playwright.config'

export default {
  ...baseConfig,
  testIgnore: [],
  testMatch: '**/device-yaml-extension.spec.ts',
}
