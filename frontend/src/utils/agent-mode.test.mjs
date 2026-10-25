import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'

const BUILTIN_QUICK_ANSWER_ID = 'builtin-quick-answer'
const BUILTIN_SMART_REASONING_ID = 'builtin-smart-reasoning'

const BUILTIN_RESEARCH_ASSISTANT_ID = 'builtin-research-assistant'
const source = readFileSync(new URL('./agent-mode.ts', import.meta.url), 'utf8')
const ast = ts.createSourceFile('agent-mode.ts', source, ts.ScriptTarget.Latest, true)
const code = ast.statements.filter(s => !ts.isImportDeclaration(s)).map(s => s.getText(ast).replace(/^export /, '')).join('\n')
const { isQuickAnswerAgentId, isAgentStreamAgentId, reconcileBuiltinAgentMode } = runInNewContext(ts.transpile(`${code}\n({ isQuickAnswerAgentId, isAgentStreamAgentId, reconcileBuiltinAgentMode })`), {
  BUILTIN_QUICK_ANSWER_ID, BUILTIN_SMART_REASONING_ID, BUILTIN_RESEARCH_ASSISTANT_ID,
})

test('isQuickAnswerAgentId treats builtin quick-answer as RAG mode', () => {
  assert.equal(isQuickAnswerAgentId('builtin-quick-answer'), true)
  assert.equal(isQuickAnswerAgentId(undefined), true)
  assert.equal(isQuickAnswerAgentId('builtin-smart-reasoning'), false)
})

test('isAgentStreamAgentId prefers selectedAgentId for builtins', () => {
  assert.equal(
    isAgentStreamAgentId('builtin-quick-answer', true),
    false,
    'stale isAgentEnabled must not flip quick-answer into agent stream',
  )
  assert.equal(isAgentStreamAgentId('builtin-smart-reasoning', false), true)
  assert.equal(isAgentStreamAgentId('custom-agent', true), true)
  assert.equal(isAgentStreamAgentId('custom-agent', false), false)
})

test('reconcileBuiltinAgentMode repairs drifted localStorage flags', () => {
  const quick = { selectedAgentId: 'builtin-quick-answer', isAgentEnabled: true }
  assert.equal(reconcileBuiltinAgentMode(quick), true)
  assert.equal(quick.isAgentEnabled, false)

  const reasoning = { selectedAgentId: 'builtin-smart-reasoning', isAgentEnabled: false }
  assert.equal(reconcileBuiltinAgentMode(reasoning), true)
  assert.equal(reasoning.isAgentEnabled, true)

  const custom = { selectedAgentId: 'custom-agent', isAgentEnabled: true }
  assert.equal(reconcileBuiltinAgentMode(custom), false)
})


test('readonly research assistant uses agent streaming even before its directory entry loads', () => {
  assert.equal(isAgentStreamAgentId('builtin-research-assistant', false), true)
  const settings = { selectedAgentId: 'builtin-research-assistant', isAgentEnabled: false }
  assert.equal(reconcileBuiltinAgentMode(settings), true)
  assert.equal(settings.isAgentEnabled, true)
})
