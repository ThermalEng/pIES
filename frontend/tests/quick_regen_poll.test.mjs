import assert from 'node:assert/strict'

import { resolveQuickRegenPollAction } from '../src/features/datasets/quickRegenPoll.ts'

const target = 42

assert.deepEqual(
  resolveQuickRegenPollAction(target, null),
  { kind: 'missing' },
)

assert.deepEqual(
  resolveQuickRegenPollAction(target, { id: 41, status: 'completed' }),
  { kind: 'keep_polling' },
)

assert.deepEqual(
  resolveQuickRegenPollAction(target, { id: 43, status: 'running' }),
  { kind: 'superseded', newerTaskId: 43, refreshList: true },
)

assert.deepEqual(
  resolveQuickRegenPollAction(target, { id: target, status: 'running' }),
  { kind: 'keep_polling' },
)

assert.deepEqual(
  resolveQuickRegenPollAction(target, { id: target, status: 'queued' }),
  { kind: 'keep_polling' },
)

assert.deepEqual(
  resolveQuickRegenPollAction(target, { id: target, status: 'cancelling' }),
  { kind: 'keep_polling' },
)

assert.deepEqual(
  resolveQuickRegenPollAction(target, { id: target, status: 'completed' }),
  { kind: 'completed', refreshList: true },
)

assert.deepEqual(
  resolveQuickRegenPollAction(target, { id: target, status: 'failed' }),
  { kind: 'failed', status: 'failed' },
)

console.log('[PASS] quick regeneration poll state machine')
