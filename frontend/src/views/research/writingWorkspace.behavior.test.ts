import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'

const source = readFileSync(new URL('./WritingWorkspace.vue', import.meta.url), 'utf8')
const script = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)![1]!
const ast = ts.createSourceFile('WritingWorkspace.ts', script, ts.ScriptTarget.Latest, true)
const changeTab = ast.statements.find(statement => ts.isFunctionDeclaration(statement) && statement.name?.text === 'changeTab')
assert.ok(changeTab)
const compiled = ts.transpileModule(`${changeTab.getText(ast)}\nglobalThis.changeTab = changeTab`, {
  compilerOptions: { target: ts.ScriptTarget.ES2022 },
}).outputText

test('writing tabs preserve source selection in the URL and load experience only after visiting', () => {
  const state: Record<string, any> = {
    route: { query: { source_kb: 'kb-a', knowledge_ids: 'one,two' } },
    experienceVisited: { value: false }, updates: [],
    router: { replace: (location: any) => { state.updates.push(location); return Promise.resolve() } },
  }
  runInNewContext(compiled, state)
  state.changeTab('experience')
  assert.equal(state.experienceVisited.value, true)
  assert.deepEqual({ ...state.updates[0].query }, { source_kb: 'kb-a', knowledge_ids: 'one,two', tab: 'experience' })
  state.changeTab('drafts')
  assert.equal(state.updates[1].query.tab, undefined)
  assert.equal(state.updates[1].query.source_kb, 'kb-a')
})

test('the independent writing page passes source filters to the draft editor', () => {
  assert.match(source, /const sourceKbId = computed[\s\S]*route\.query\.source_kb/)
  assert.match(source, /const selectedIds = computed[\s\S]*route\.query\.knowledge_ids/)
  assert.match(source, /<ResearchDraftEditor[^>]+:source-kb-id="sourceKbId"[^>]+:selected-ids="selectedIds"/)
  assert.match(source, /<WritingLibraryBrowser v-if="experienceVisited"/)
})
