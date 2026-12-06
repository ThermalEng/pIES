/**
 * 校验 feature 公开入口(页面组合真正需要的请求与纯映射)。
 */

export { runValidation } from './api'
export { validationResultFromServer } from './mappers'
export type {
  ValidationReportDto,
  ValidationRunResponseDto,
} from './contracts'
