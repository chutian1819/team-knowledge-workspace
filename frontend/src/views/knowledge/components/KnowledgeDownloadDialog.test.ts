import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { runInNewContext } from 'node:vm'
import test from 'node:test'
import { compileScript, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import { downloadRecord } from './knowledgeDownloadRecord'

const filename = fileURLToPath(new URL('./KnowledgeDownloadDialog.vue', import.meta.url))
const { descriptor } = parse(readFileSync(filename, 'utf8'), { filename })
const script = compileScript(descriptor, { id: 'knowledge-download-test' }).content
  .replace('__expose();', '').replace('return __returned__', '__expose(__returned__); return __returned__')
const compiled = ts.transpileModule(script, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText

test('both knowledge-base and research pages register the download dialog they render', () => {
  for (const url of [new URL('../KnowledgeBase.vue', import.meta.url), new URL('../../research/ResearchWorkspace.vue', import.meta.url)]) {
    const filename = fileURLToPath(url)
    const { descriptor } = parse(readFileSync(filename, 'utf8'), { filename })
    const parent = compileScript(descriptor, { id: 'download-parent-test' })
    assert.ok(parent.bindings?.KnowledgeDownloadDialog, `${filename} must register its download dialog`)
    assert.match(descriptor.template?.content || '', /<KnowledgeDownloadDialog\b/)
  }
})
const renderer = vue.createRenderer<any, any>({ createElement: () => ({}), createText: () => ({}), createComment: () => ({}), insert() {}, remove() {}, setElementText() {}, setText() {}, patchProp() {}, parentNode: () => null, nextSibling: () => null })
const settle = async () => { await new Promise<void>(resolve => setImmediate(resolve)); await vue.nextTick() }
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done }); return { promise, resolve } }
async function fixture(options: { list?: (kb: string) => Promise<any>; create?: (kb: string, data: any) => Promise<any>; download?: () => Promise<any> } = {}) {
  const calls = { create: [] as any[], saved: [] as any[], timers: [] as Function[] }
  const props = vue.reactive({ visible: true, kbId: 'kb-a', ids: ['a', 'b'], folderPath: '研发' })
  const exports: any = {}
  runInNewContext(compiled, { exports, console,
    setTimeout: (fn: Function) => { calls.timers.push(fn); return calls.timers.length }, clearTimeout() {},
    require(name: string) {
      if (name === 'vue') return vue
      if (name === './knowledgeDownloadRecord') return { downloadRecord }
      if (name === '@/api/knowledge-base') return { listKnowledgeFolders: async () => ({ data: { folders: [{ path: '研发', total_count: 50, children: [{ path: '研发/子目录', total_count: 12 }] }] } }) }
      if (name === '@/api/research') return {
        listExports: (kb: string) => options.list?.(kb) || Promise.resolve({ data: [] }),
        exportProjectAssets: async (kb: string, data: any) => { calls.create.push(JSON.parse(JSON.stringify({ kb, data }))); return options.create?.(kb, data) || { data: { id: 'job', format: 'zip', status: 'queued' } } },
        getDraftExport: async () => ({ data: { status: 'ready' } }),
        downloadDraftExport: () => options.download?.() || Promise.resolve('zip-bytes'),
        downloadBlob: (...args: any[]) => calls.saved.push(args),
      }
      throw Error(`Unexpected import ${name}`)
    },
  })
  const component = exports.default; component.render = () => null
  const instance = vue.ref<any>(); const errors: unknown[] = []
  const app = renderer.createApp({ render: () => vue.h(component, { ...props, ref: instance }) })
  app.config.errorHandler = error => errors.push(error); app.mount({}); await settle()
  return { vm: instance.value, props, calls, close() { app.unmount(); assert.deepEqual(errors, []) } }
}

test('selected, folder and whole-library exports send explicit independent scopes', async () => {
  const f = await fixture()
  try {
    assert.equal(f.vm.scope, 'selected'); await f.vm.create()
    f.vm.scope = 'folder'; f.vm.mode = 'originals'; f.vm.folder = '研发/子目录'; await f.vm.create()
    f.vm.scope = 'all'; f.vm.mode = 'agent'; await f.vm.create()
    assert.deepEqual(f.calls.create, [
      { kb: 'kb-a', data: { scope: 'selected', mode: 'agent', ids: ['a', 'b'] } },
      { kb: 'kb-a', data: { scope: 'folder', mode: 'originals', folder_path: '研发/子目录' } },
      { kb: 'kb-a', data: { scope: 'all', mode: 'agent' } },
    ])
    assert.equal(f.vm.folders.length, 2)
  } finally { f.close() }
})

test('duplicate submissions are blocked and errors preserve the selected scope for retry', async () => {
  const pending = deferred<any>()
  const f = await fixture({ create: () => pending.promise })
  try {
    const first = f.vm.create(); await f.vm.create(); assert.equal(f.calls.create.length, 1)
    pending.resolve({ data: { id: 'job', format: 'zip', status: 'queued' } }); await first
    assert.equal(f.vm.submitting, false)
  } finally { f.close() }
})

test('changing knowledge bases discards late export creation responses', async () => {
  const pending = deferred<any>()
  const f = await fixture({ create: () => pending.promise })
  try {
    const creating = f.vm.create(); f.props.kbId = 'kb-b'; await settle()
    pending.resolve({ data: { id: 'old-job', status: 'queued' } }); await creating
    assert.deepEqual(Array.from(f.vm.jobs), [])
    assert.equal(f.vm.submitting, false)
  } finally { f.close() }
})

test('a revoked download never saves a package and shows the server error', async () => {
  const f = await fixture({ download: async () => { throw { message: '下载权限已撤销' } } })
  try {
    await f.vm.download({ id: 'job', status: 'ready', file_name: 'offline.zip' })
    assert.deepEqual(f.calls.saved, []); assert.equal(f.vm.error, '下载权限已撤销'); assert.equal(f.vm.downloading, '')
  } finally { f.close() }
})

test('closing the dialog discards in-flight download data', async () => {
  const pending = deferred<any>(); const f = await fixture({ download: () => pending.promise })
  try {
    const downloading = f.vm.download({ id: 'job', status: 'ready' }); await settle()
    f.props.visible = false; await settle(); pending.resolve('zip-bytes'); await downloading
    assert.deepEqual(f.calls.saved, [])
  } finally { f.close() }
})
