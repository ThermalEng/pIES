/**
 * 生成器与求解器数学模型能力只读匹配辅助（无网络、无 React 依赖）。
 *
 * 与后端 computation/contracts/compatibility.py 的 Layer 1 + Layer 2 规则同形，
 * 仅用于计算配置页与制品详情页的即时只读展示与非阻断提醒；权威校验始终由后端执行。
 */

import type {
  GeneratorMathModelDto,
  PluginMathModelDto,
  SolverMathModelDto,
  StageCatalogEntryDto,
} from './contracts'

/** 混合整数类型天然包容对应的连续特例（连续退化包容规则）。 */
export const PROBLEM_TYPE_SUBSUMED_BY: Readonly<Record<string, readonly string[]>> = {
  lp: ['lp', 'milp'],
  qp: ['qp', 'miqp'],
  socp: ['socp', 'misocp'],
  nlp: ['nlp', 'minlp'],
}

export function isGeneratorMathModel(
  value: PluginMathModelDto | null | undefined,
): value is GeneratorMathModelDto {
  return value != null && 'problem_type' in value
}

export function isSolverMathModel(
  value: PluginMathModelDto | null | undefined,
): value is SolverMathModelDto {
  return value != null && 'supported_problem_types' in value
}

export function formatProblemTypeLabel(problemType: string): string {
  return problemType.trim().toUpperCase()
}

/** 判定求解器声明的 supported_problem_types 是否支持目标问题类型（含连续退化包容）。 */
export function problemTypeSupported(
  requiredType: string,
  supportedTypes: readonly string[],
): boolean {
  const supported = new Set(supportedTypes)
  if (supported.has(requiredType)) return true
  const accepted = PROBLEM_TYPE_SUBSUMED_BY[requiredType]
  return Boolean(accepted && accepted.some((candidate) => supported.has(candidate)))
}

export type GeneratorSolverPairAssessment =
  | {
      status: 'compatible'
      missingConditionalCapabilities: string[]
      checkedMathModel: boolean
    }
  | {
      status: 'incompatible_contract'
      generatorProduces: string[]
      solverConsumes: string[]
    }
  | {
      status: 'incompatible_math_model'
      problemType: string
      supportedProblemTypes: string[]
      missingCapabilities: string[]
    }

/** 只读评估生成器与求解器配对（Layer 1 求解包契约 + Layer 2 数学能力声明）。 */
export function assessGeneratorSolverPair(
  gen: Pick<StageCatalogEntryDto, 'produces' | 'math_model'>,
  sol: Pick<StageCatalogEntryDto, 'consumes' | 'math_model'>,
): GeneratorSolverPairAssessment {
  const genProduces = gen.produces
  const solConsumes = sol.consumes
  const contractOverlap = solConsumes.length > 0 && genProduces.some((c) => solConsumes.includes(c))
  if (!contractOverlap) {
    return {
      status: 'incompatible_contract',
      generatorProduces: genProduces,
      solverConsumes: solConsumes,
    }
  }

  if (!isGeneratorMathModel(gen.math_model) || !isSolverMathModel(sol.math_model)) {
    return {
      status: 'compatible',
      missingConditionalCapabilities: [],
      checkedMathModel: false,
    }
  }

  const genMm = gen.math_model
  const solMm = sol.math_model
  const supportedCaps = new Set(solMm.supported_capabilities)
  const typeOk = problemTypeSupported(genMm.problem_type, solMm.supported_problem_types)
  const missingReq = [...genMm.required_capabilities]
    .filter((cap) => !supportedCaps.has(cap))
    .sort()

  if (!typeOk || missingReq.length > 0) {
    return {
      status: 'incompatible_math_model',
      problemType: genMm.problem_type,
      supportedProblemTypes: [...solMm.supported_problem_types],
      missingCapabilities: missingReq,
    }
  }

  const missingCond = [...(genMm.conditional_capabilities ?? [])]
    .filter((cap) => !supportedCaps.has(cap))
    .sort()

  return {
    status: 'compatible',
    missingConditionalCapabilities: missingCond,
    checkedMathModel: true,
  }
}
