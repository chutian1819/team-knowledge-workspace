import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import { computed, ref, watch, reactive, nextTick, effectScope } from 'vue'
import ts from 'typescript'
import { shareNotificationItems } from '../utils/shareNotifications'

const source = readFileSync(new URL('./shareNotifications.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source.replace(/^import[^\n]+\n/gm, '').replace('export const', 'const')
  + '\nglobalThis.createStore = useShareNotificationsStore', { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText

function fixture(t: { after: (fn: () => void) => void }) {
  const auth = reactive({ user: { id: 'alice' }, effectiveTenantId: 1, isLoggedIn: true })
  const state: Record<string, any> = {
    computed, ref, watch, defineStore: (_: string, setup: unknown) => setup,
    useAuthStore: () => auth, shareNotificationItems, calls: 0, writes: [],
    listSharedKnowledgeBases: async () => { state.calls++; return { success: true, data: [{ share_id: 'first', shared_at: '2026-10-23', knowledge_base: { id: 'kb' } }] } },
    getCurrentUser: async () => ({ success: true, data: { user: { preferences: { read_share_ids: [] } } } }),
    updateMyPreferences: async (patch: any) => { state.writes.push(patch); return { success: true, data: patch } },
  }
  runInNewContext(compiled, state)
  const scope = effectScope()
  const store = scope.run(() => state.createStore())
  t.after(() => scope.stop())
  return { state, auth, store }
}

test('refreshes share one request, read state persists and server revocation removes notifications', async t => {
  const { state, store } = fixture(t)
  await Promise.all([store.refresh(), store.refresh()])
  assert.equal(state.calls, 1)
  assert.equal(store.unreadCount.value, 1)
  await store.markRead(['first', 'unauthorized'])
  assert.deepEqual(Array.from(state.writes[0].read_share_ids), ['first'])
  assert.equal(store.unreadCount.value, 0)
  state.listSharedKnowledgeBases = async () => ({ success: true, data: [] })
  await store.refresh()
  assert.equal(store.items.value.length, 0)
})

test('a late response from the previous account cannot repopulate the next account', async t => {
  const { state, auth, store } = fixture(t)
  await store.refresh()
  let finish: (value: unknown) => void = () => {}
  state.listSharedKnowledgeBases = () => new Promise(resolve => { finish = resolve })
  const previous = store.refresh()
  auth.user = { id: 'bob' }
  state.listSharedKnowledgeBases = async () => ({ success: true, data: [] })
  await nextTick()
  await store.refresh()
  finish({ success: true, data: [{ share_id: 'private', knowledge_base: { id: 'private' } }] })
  await previous
  assert.equal(store.items.value.length, 0)
})

test('failed acknowledgements stay unread and report the synchronization error', async t => {
  const { state, store } = fixture(t)
  await store.refresh()
  state.updateMyPreferences = async () => ({ success: false })
  await store.markRead(['first'])
  assert.equal(store.unreadCount.value, 1)
  assert.equal(store.error.value, true)
})
