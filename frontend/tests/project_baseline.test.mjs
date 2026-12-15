import assert from 'node:assert/strict'
import { createRequestFromInput } from '../src/features/projects/mappers.ts'
import { projectVersionFromServer } from '../src/features/project-versions/mappers.ts'

const baseline = { baseline_resolution: '1h', baseline_start_year: 2026, baseline_operation_years: 7, baseline_scenario_mode: 'single' }
const request = createRequestFromInput({ name: 'DAG', ...baseline })
for (const [key, value] of Object.entries(baseline)) assert.equal(request[key], value)

const project_baseline = { resolution: '1h', start_year: 2026, operation_years: 7, scenario_mode: 'single' }
assert.deepEqual(projectVersionFromServer({ project_baseline }).project_baseline, project_baseline)
