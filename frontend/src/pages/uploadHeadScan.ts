/** 上传文件头判定(读取前 4KB 判断是否为自描述 step 文件)。 */

export { decideHeadMode, readAndDecideHead } from '../features/datasets/uploadHeadScan'
export type { HeadScanDecision, HeadScanMode } from '../features/datasets/uploadHeadScan'
