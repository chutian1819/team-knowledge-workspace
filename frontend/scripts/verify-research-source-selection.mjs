// Opt-in browser regression using the live workspace's checkbox bindings and
// handlers with the installed TDesign component. No account or backend needed.
import assert from 'node:assert/strict';
import { readFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import ts from 'typescript';
import { createServer } from 'vite';
import vue from '@vitejs/plugin-vue';

const executablePath = process.env.WORKSPACE_TEST_CHROMIUM;
const playwrightPath = process.env.WORKSPACE_TEST_PLAYWRIGHT;
assert.ok(executablePath && playwrightPath, 'Set WORKSPACE_TEST_CHROMIUM and WORKSPACE_TEST_PLAYWRIGHT');
const { chromium } = await import(pathToFileURL(playwrightPath).href);
const root = fileURLToPath(new URL('../', import.meta.url));
const workspace = await readFile(new URL('../src/views/research/ResearchWorkspace.vue', import.meta.url), 'utf8');
const script = workspace.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const ast = ts.createSourceFile('workspace.ts', script, ts.ScriptTarget.Latest, true);
const functions = ast.statements.filter(s => ts.isFunctionDeclaration(s) && ['selectSource', 'toggleAll', 'displayName'].includes(s.name?.text));
assert.equal(functions.length, 3);
const allSelected = ast.statements.find(s => ts.isVariableStatement(s) && s.declarationList.declarations.some(d => d.name.getText(ast) === 'allSelected')).getText(ast);
const row = workspace.match(/<t-checkbox class="source-checkbox"[\s\S]*?\/>/)[0];
const all = workspace.match(/<t-checkbox :checked="allSelected"[\s\S]*?\/>/)[0];
const fixture = `<script setup lang="ts">
import { ref, computed } from 'vue';
const sourceList = ref([{id:'doc-a',title:'原始资料 A'},{id:'doc-b',title:'原始资料 B'}]);
const selectedIds = ref<string[]>([]); const loading = ref(false);
${allSelected}
${functions.map(s => s.getText(ast)).join('\n')}
</script>
<template><section>${all}<div v-for="item in sourceList" :key="item.id">${row}</div><output>{{selectedIds.join(',')}}</output></section></template>`;
const cacheDir = await mkdtemp(join(tmpdir(), 'weknora-selection-vite-'));
const fixtureID = join(root, 'selection-fixture.vue');
const server = await createServer({root, cacheDir, configFile:false, plugins:[vue(),{
 name:'workspace-selection-fixture',
 resolveId(id){if(id==='/selection-fixture.vue')return fixtureID;},
 load(id){if(id===fixtureID)return fixture;},
 configureServer(server){server.middlewares.use(async(req,res,next)=>{
  if(req.url?.startsWith('/api/v1/')){
   const path=new URL(req.url,'http://fixture').pathname;
   const docs=Array.from({length:9},(_,index)=>({id:`doc-${String.fromCharCode(97+index)}`,title:index?`${index.toString().padStart(2,'0')} · 原始资料`:'00 · 演示导览与建议提问',knowledge_base_id:'kb-a',type:'file',parse_status:'completed',enable_status:'enabled'}));
   const data=path==='/api/v1/knowledge-bases'?[{id:'kb-a',name:'测试资料集',creator_id:'owner',type:'document',indexing_strategy:{wiki_enabled:true,keyword_enabled:true}}]:path==='/api/v1/knowledge-bases/kb-a/knowledge'?docs:path==='/api/v1/organizations'?{organizations:[]}:path==='/api/v1/research/capture/inbox'?null:[];
   res.setHeader('Content-Type','application/json');res.end(JSON.stringify({success:true,data,total:docs.length}));return;
  }
  if(req.url==='/workspace-fixture.html'){
   res.setHeader('Content-Type','text/html');
   res.end(await server.transformIndexHtml(req.url,`<!doctype html><html><body><div id="app"></div><script type="module">
import {createApp,h} from 'vue'; import {createPinia} from 'pinia'; import {createRouter,createMemoryHistory,RouterView} from 'vue-router';
import TDesign from 'tdesign-vue-next'; import 'tdesign-vue-next/dist/tdesign.css'; import '/src/assets/theme/theme.css'; import '/src/assets/theme/tdesign-overrides.less';
import Workspace from '/src/views/research/ResearchWorkspace.vue'; import i18n from '/src/i18n/index.ts'; import {useAuthStore} from '/src/stores/auth.ts'; import {useSettingsStore} from '/src/stores/settings.ts';
import {installTDesignIconOfflineGuard} from '/src/utils/tdesign-icon-offline.ts';installTDesignIconOfflineGuard();
const router=createRouter({history:createMemoryHistory(),routes:[{path:'/research',name:'researchWorkspace',component:Workspace},{path:'/platform/creatChat',component:{render:()=>h('p','Chat')}}]});
const app=createApp({render:()=>h(RouterView)});app.use(createPinia()).use(TDesign).use(i18n).use(router);
const auth=useAuthStore();auth.user={id:'owner',username:'Fixture'};auth.tenant={id:1,name:'Fixture'};auth.memberships=[{tenant_id:1,role:'owner'}];
window.fixtureSettings=useSettingsStore();window.fixtureErrors=[];app.config.errorHandler=error=>window.fixtureErrors.push(error.message);
await router.push('/research?kb=kb-a');await router.isReady();app.mount('#app');
</script></body></html>`));return;
  }
  if(req.url!=='/selection-fixture.html')return next();
  res.setHeader('Content-Type','text/html');
  res.end(await server.transformIndexHtml(req.url,`<!doctype html><html><body><div id="app"></div><script type="module">
import {createApp} from 'vue'; import TDesign from 'tdesign-vue-next'; import 'tdesign-vue-next/dist/tdesign.css';
import Fixture from '/selection-fixture.vue'; createApp(Fixture).use(TDesign).mount('#app');
</script></body></html>`));
 });},
}], resolve:{alias:{'@':join(root,'src')}}, optimizeDeps:{entries:[],include:['vue','vue-router','pinia','tdesign-vue-next']}, server:{host:'127.0.0.1',port:0}});
let browser;
try {
 await server.listen();
 browser=await chromium.launch({executablePath,headless:true});
 const page=await browser.newPage(); const errors=[];
 page.setDefaultTimeout(15000);
 page.on('pageerror',error=>errors.push(error.message));
 await page.goto(server.resolvedUrls.local[0]+'selection-fixture.html');
 const rows=page.locator('.source-checkbox input');
 await rows.first().waitFor();
 await rows.nth(0).check({force:true});
 assert.equal(await rows.nth(0).isChecked(),true);
 assert.equal(await page.locator('output').textContent(),'doc-a');
 await rows.nth(1).check({force:true});
 assert.equal(await page.locator('output').textContent(),'doc-a,doc-b');
 await rows.nth(0).uncheck({force:true});
 assert.equal(await page.locator('output').textContent(),'doc-b');
 const allBox=page.locator('section > label input');
 await allBox.check({force:true});
 assert.equal(await page.locator('output').textContent(),'doc-a,doc-b');
 await allBox.uncheck({force:true});
 assert.equal(await page.locator('output').textContent(),'');
 // Exercise the visible label and keyboard activation as well as native input.
 await page.locator('.source-checkbox').nth(0).click();
 assert.equal(await page.locator('output').textContent(),'doc-a');
 await page.locator('.source-checkbox').nth(0).focus();
 await page.keyboard.press('Space');
 assert.equal(await page.locator('output').textContent(),'');
 assert.deepEqual(errors,[]);
 console.log('PASS: source check/uncheck, multiple selection, select-all, clear-all, label click and keyboard preserve the exact selection');
 for(const viewport of [{width:1280,height:900},{width:390,height:844}]){
  await page.setViewportSize(viewport);
  await page.goto(server.resolvedUrls.local[0]+'workspace-fixture.html');
  await page.locator('.source-row').nth(8).waitFor();
  assert.equal(await page.locator('.source-row').count(),9);
  // Click the visible TDesign control, as a person does. Its decorative span
  // overlays the native input, so a normal Playwright input.check is not the
  // same interaction (and may fail actionability before any application event).
  const visibleBoxes=page.locator('.source-checkbox .t-checkbox__input');
  await page.locator('.source-table-head .t-checkbox__input').click();
  assert.match(await page.locator('.selection-bar').textContent(),/已选择 9 份/);
  assert.equal(await page.locator('.source-checkbox input:checked').count(),9);
  await page.locator('.source-table-head .t-checkbox__input').click();
  assert.equal(await page.locator('.source-checkbox input:checked').count(),0);
  await visibleBoxes.nth(0).click();
  assert.equal(await page.locator('.source-checkbox input').nth(0).isChecked(),true);
  assert.match(await page.locator('.selection-bar').textContent(),/已选择 1 份/);
  await visibleBoxes.nth(1).click();
  assert.match(await page.locator('.selection-bar').textContent(),/已选择 2 份/);
  await visibleBoxes.nth(0).click();
  await page.locator('.selection-bar').getByRole('button',{name:'资料问答',exact:true}).click();
  const state=await page.evaluate(()=>({
   agent:window.fixtureSettings.settings.selectedAgentId,
   files:window.fixtureSettings.settings.selectedFiles,
   kbs:window.fixtureSettings.settings.selectedKnowledgeBases,
   fileKbMap:window.fixtureSettings.settings.selectedFileKbMap,
   errors:window.fixtureErrors,
  }));
  assert.deepEqual(state,{agent:'builtin-research-assistant',files:['doc-b'],kbs:[],fileKbMap:{'doc-b':'kb-a'},errors:[]});
  console.log(`PASS: ${viewport.width}x${viewport.height}, 9-source production workspace: select-all, clear-all, visible-checkbox selection and exact doc-b chat scope`);
 }
 assert.deepEqual(errors,[]);
} finally {
 await browser?.close(); await server.close(); await rm(cacheDir,{recursive:true,force:true});
}
