import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import { resolveWikiKnowledgeBaseId, wikiSourceIds, verifiedWikiSources } from '../../../utils/wikiNavigation'

const source = readFileSync(new URL('./AgentStreamDisplay.vue', import.meta.url), 'utf8')
const script = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)![1]!
const ast = ts.createSourceFile('wiki-drawer.ts', script, ts.ScriptTarget.Latest, true)
const names = new Set(['openWikiDrawer', 'loadWikiSources', 'wikiSourceHref', 'getKbIdForWiki'])
const functions = ast.statements.filter(s => ts.isFunctionDeclaration(s) ? names.has(s.name?.text || '')
  : ts.isVariableStatement(s) && s.declarationList.declarations.some(d => names.has(d.name.getText(ast))))
assert.equal(functions.length, 4)
const compiled = ts.transpileModule(`let wikiDrawerRequest = 0;\n${functions.map(s => s.getText(ast)).join('\n')}\nglobalThis.actions = { openWikiDrawer, wikiSourceHref, getKbIdForWiki }`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText

function drawer(options: { page?: (kb: string, slug: string) => Promise<any>; batch?: (query: string, kb: string) => Promise<any> } = {}) {
  const calls: any[] = [], warnings: string[] = []
  const state: Record<string, any> = {
    props: { embeddedMode: false, session: { agentEventStream: [] } }, route: { params: {} },
    currentWikiKbId: { value: '' }, wikiDrawerPage: { value: null }, wikiDrawerVisible: { value: false },
    wikiSources: { value: [] }, wikiSourcesLoading: { value: false }, wikiSourcesUnavailable: { value: false },
    wikiSourceIds, verifiedWikiSources, resolveWikiKnowledgeBaseId, URLSearchParams,
    getWikiPage: options.page || (async (kb: string, slug: string) => ({ data: { knowledge_base_id: kb, slug, source_refs: ['doc-a|Hint', 'foreign', 'deleted'] } })),
    batchQueryKnowledge: async (query: string, kb: string) => {
      calls.push({ query, kb })
      return options.batch ? options.batch(query, kb) : { data: [
        { id: 'doc-a', knowledge_base_id: kb, title: 'Original A' },
        { id: 'foreign', knowledge_base_id: 'other-kb', title: 'Other' },
      ] }
    },
    router: { resolve: (location: any) => ({ href: `${location.path}?${new URLSearchParams(location.query)}` }) },
    MessagePlugin: { warning: (message: string) => warnings.push(message) }, t: (key: string) => key,
    console: { error() {} },
  }
  runInNewContext(compiled, state)
  return { state, calls, warnings }
}

test('Wiki preview loads sources in the exact KB and links only verified originals', async () => {
  const { state, calls } = drawer()
  await state.actions.openWikiDrawer('kb-a', 'concept/topic')
  assert.equal(state.wikiDrawerVisible.value, true)
  assert.equal(calls[0].kb, 'kb-a')
  assert.deepEqual(new URLSearchParams(calls[0].query).getAll('ids'), ['doc-a', 'foreign', 'deleted'])
  assert.equal(state.wikiSources.value.length, 1)
  assert.equal(state.wikiSourcesUnavailable.value, true)
  assert.equal(state.actions.wikiSourceHref(state.wikiSources.value[0]), '/platform/knowledge-bases/kb-a?knowledge_id=doc-a')
})

test('mismatched page identity is rejected before fetching sources', async () => {
  const { state, calls, warnings } = drawer({ page: async () => ({ data: { knowledge_base_id: 'wrong-kb', slug: 'concept/topic' } }) })
  await state.actions.openWikiDrawer('kb-a', 'concept/topic')
  assert.equal(calls.length, 0)
  assert.equal(state.wikiDrawerVisible.value, false)
  assert.equal(warnings.length, 1)
})

test('source lookup failures do not create links from raw source_refs', async () => {
  const { state } = drawer({ batch: async () => { throw new Error('forbidden') } })
  await state.actions.openWikiDrawer('kb-a', 'concept/topic')
  assert.equal(state.wikiSources.value.length, 0)
  assert.equal(state.wikiSourcesUnavailable.value, true)
  assert.equal(state.wikiSourcesLoading.value, false)
})

test('a slower earlier page cannot overwrite a newly opened Wiki page', async () => {
  let release!: (value: unknown) => void
  const { state, calls } = drawer({ page: async (kb, slug) => slug === 'old'
    ? new Promise(resolve => { release = resolve })
    : { data: { knowledge_base_id: kb, slug, source_refs: [] } } })
  const first = state.actions.openWikiDrawer('kb-a', 'old')
  await state.actions.openWikiDrawer('kb-b', 'new')
  release({ data: { knowledge_base_id: 'kb-a', slug: 'old', source_refs: ['old-doc'] } })
  await first
  assert.equal(state.wikiDrawerPage.value.slug, 'new')
  assert.equal(state.currentWikiKbId.value, 'kb-b')
  assert.equal(calls.length, 0)
})

test('live component refuses a Wiki citation with multiple matching knowledge bases', () => {
  const { state } = drawer()
  state.props.session.agentEventStream = [{ type: 'tool_call', tool_data: { found_kbs: { same: ['kb-a', 'kb-b'] } } }]
  assert.equal(state.actions.getKbIdForWiki('same'), '')
})
