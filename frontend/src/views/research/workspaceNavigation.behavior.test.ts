import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import { sectionSourceBases } from './workspaceNavigation'

// Run the actual component transitions so a correct helper cannot mask stale UI wiring.
const source = readFileSync(new URL('./ResearchWorkspace.vue', import.meta.url), 'utf8')
const script = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)![1]!
const ast = ts.createSourceFile('ResearchWorkspace.ts', script, ts.ScriptTarget.Latest, true)
const transitions = ast.statements.filter(statement => ts.isFunctionDeclaration(statement)
  && ['chooseProject', 'syncLocation', 'writeSources'].includes(statement.name?.text || ''))
const guard = ast.statements.find(statement => ts.isExpressionStatement(statement)
  && ts.isCallExpression(statement.expression) && statement.expression.expression.getText(ast) === 'onBeforeRouteUpdate')
assert.equal(transitions.length, 3)
assert.ok(guard)
const compiled = ts.transpileModule(`${transitions.map(statement => statement.getText(ast)).join('\n')}\n${guard.getText(ast)}\nglobalThis.actions = { chooseProject, syncLocation, writeSources }`, {
  compilerOptions: { target: ts.ScriptTarget.ES2022 },
}).outputText

function workspace() {
  const own = [{ id: 'inbox', name: '我的收件箱' }, { id: 'research', name: '具身智能' }]
  const shared = [
    { organization_id: 'alpha', knowledge_base: { id: 'team-a' } },
    { organization_id: 'beta', knowledge_base: { id: 'team-b' } },
  ]
  const state: Record<string, any> = {
    inboxId: { value: 'inbox' }, busy: { value: '' }, initialSectionResolved: true,
    section: { value: 'team' }, kbId: { value: 'team-a' }, selectedProject: { value: '' },
    knowledgeBases: { value: own }, sharedBases: { value: shared },
    selectedIds: { value: [] }, selectionReady: { value: true },
    route: { name: 'teamProjects', query: { section: 'team', kb: 'team-a' } },
    routeUpdates: [], navigations: [],
  }
  state.sectionBases = { get value() { return sectionSourceBases(state.section.value, own, shared, state.selectedProject.value, state.inboxId.value) } }
  state.router = {
    replace: (location: any) => { state.routeUpdates.push(location); state.route.query = location.query; return Promise.resolve() },
    push: (location: any) => { state.navigations.push(location); return Promise.resolve() },
  }
  state.onBeforeRouteUpdate = (handler: any) => { state.guard = handler }
  runInNewContext(compiled, state)
  return state
}

test('project filters are independent from personal collections and preserve their URL state', () => {
  const state = workspace()
  state.actions.chooseProject('beta')
  assert.equal(state.selectedProject.value, 'beta')
  assert.equal(state.kbId.value, 'team-b')
  assert.deepEqual({ ...state.routeUpdates.at(-1).query }, { section: 'team', kb: 'team-b', project: 'beta' })
  state.actions.chooseProject('beta')
  assert.equal(state.selectedProject.value, '')
  assert.equal(state.kbId.value, 'team-a')
  assert.equal(state.routeUpdates.at(-1).query.project, undefined)
})

test('an empty project clears the collection and removes stale collection query state', () => {
  const state = workspace()
  state.sharedBases.value = [{ organization_id: 'alpha', knowledge_base: { id: 'team-a' } }]
  state.sectionBases = { get value() { return sectionSourceBases(state.section.value, state.knowledgeBases.value, state.sharedBases.value, state.selectedProject.value, state.inboxId.value) } }
  state.actions.chooseProject('beta')
  assert.equal(state.kbId.value, '')
  assert.equal(state.routeUpdates.at(-1).query.kb, undefined)
  assert.equal(state.routeUpdates.at(-1).query.project, 'beta')
})

test('writing is a separate destination and carries the collection and selected sources', () => {
  const state = workspace()
  state.selectedIds.value = ['one', 'two']
  state.actions.writeSources()
  assert.deepEqual(state.navigations.map((item: any) => ({ ...item, query: { ...item.query } })), [{
    path: '/platform/writing',
    query: { source_kb: 'team-a', knowledge_ids: 'one,two' },
  }])
  state.selectedIds.value = []
  state.actions.writeSources()
  assert.equal(state.navigations[state.navigations.length - 1].query.knowledge_ids, undefined)
  state.selectionReady.value = false
  state.selectedIds.value = ['pending']
  state.actions.writeSources()
  assert.equal(state.navigations.length, 2)
})

test('busy operations block project and external collection changes', () => {
  const state = workspace()
  state.busy.value = 'capture'
  state.actions.chooseProject('beta')
  assert.equal(state.selectedProject.value, '')
  assert.equal(state.kbId.value, 'team-a')
  assert.equal(state.guard({ query: { section: 'team', kb: 'team-b' } }), false)
  state.busy.value = ''
  assert.equal(state.guard({ query: { section: 'team', kb: 'team-b' } }), true)
})
