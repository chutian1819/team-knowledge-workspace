import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import { chatSourceScope, collectionWikiEnabled } from './workspaceState'

const source = readFileSync(new URL('./ResearchWorkspace.vue', import.meta.url), 'utf8')
const script = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)![1]!
const ast = ts.createSourceFile('workspace.ts', script, ts.ScriptTarget.Latest, true)
const action = ast.statements.find(s => ts.isFunctionDeclaration(s) && s.name?.text === 'askSources')!
const compiled = ts.transpileModule(`${action.getText(ast)}\nglobalThis.askSources = askSources`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText

function openChat(wiki: boolean, selected: string[] = []) {
  const state: Record<string, any> = {
    kbId: { value: 'kb-a' }, selectedIds: { value: selected }, selectionReady: { value: true },
    wikiEnabled: { value: wiki }, chatSourceScope,
    BUILTIN_QUICK_ANSWER_ID: 'builtin-quick-answer', BUILTIN_RESEARCH_ASSISTANT_ID: 'builtin-research-assistant',
    router: { push: (path: string) => { state.path = path } },
  }
  const settings: any = {
    settings: { selectedTags: [{ id: 'stale', kbId: 'old-kb' }] },
    selectAgent(id: string) { this.agent = id; this.files = []; this.kbs = []; this.settings.selectedTags = [] },
    selectKnowledgeBases(ids: string[]) { this.kbs = ids }, clearFiles() { this.files = [] }, addFile(id: string) { this.files.push(id) },
  }
  state.settings = settings
  runInNewContext(compiled, state)
  state.askSources()
  return settings
}

test('Wiki capability selects the readonly assistant without widening document scope', () => {
  const settings = openChat(true, ['doc-a', 'doc-a'])
  assert.equal(settings.agent, 'builtin-research-assistant')
  assert.deepEqual(Array.from(settings.kbs), [])
  assert.deepEqual(Array.from(settings.files), ['doc-a'])
  assert.deepEqual({ ...settings.settings.selectedFileKbMap }, { 'doc-a': 'kb-a' })
  assert.equal(settings.settings.selectedTags.length, 0, 'unrelated tags from a previous chat cannot leak into this collection')
})

test('whole-collection chat retains exactly one selected KB in both modes', () => {
  for (const wiki of [true, false]) {
    const settings = openChat(wiki)
    assert.equal(settings.agent, wiki ? 'builtin-research-assistant' : 'builtin-quick-answer')
    assert.deepEqual(Array.from(settings.kbs), ['kb-a'])
    assert.deepEqual(Array.from(settings.files), [])
  }
})

test('only source collections with an affirmative Wiki capability use the assistant', () => {
  assert.equal(collectionWikiEnabled({ indexing_strategy: { wiki_enabled: true } }), true)
  assert.equal(collectionWikiEnabled({ capabilities: { wiki: true } }), true)
  assert.equal(collectionWikiEnabled({ capabilities: { wiki: false }, indexing_strategy: { wiki_enabled: true } }), false)
  assert.equal(collectionWikiEnabled({ wiki_config: { research_only: true }, indexing_strategy: { wiki_enabled: true } }), false)
  assert.equal(collectionWikiEnabled({}), false)
  assert.equal(collectionWikiEnabled(undefined), false)
})
