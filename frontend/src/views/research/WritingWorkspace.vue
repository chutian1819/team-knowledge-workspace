<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { listKnowledgeBases } from '@/api/knowledge-base'
import { listMyOrganizations, listOrganizationSharedKnowledgeBases, listSharedKnowledgeBases } from '@/api/organization'
import ResearchDraftEditor from './ResearchDraftEditor.vue'
import WritingLibraryBrowser from './WritingLibraryBrowser.vue'
import { errorMessage } from './workspaceState'

const route = useRoute()
const router = useRouter()
const knowledgeBases = ref<any[]>([])
const sharedBases = ref<any[]>([])
const loading = ref(false)
const loaded = ref(false)
const error = ref('')
const experienceVisited = ref(route.query.tab === 'experience')
const tab = computed<'drafts' | 'experience'>(() => route.query.tab === 'experience' ? 'experience' : 'drafts')
const sourceKbId = computed(() => typeof route.query.source_kb === 'string' ? route.query.source_kb : '')
const selectedIds = computed(() => typeof route.query.knowledge_ids === 'string'
  ? [...new Set(route.query.knowledge_ids.split(',').map(id => id.trim()).filter(Boolean))]
  : [])
const allBases = computed(() => [...new Map([
  ...sharedBases.value.map(item => ({ ...item.knowledge_base, research_permission: item.my_permission || item.permission })),
  ...knowledgeBases.value,
].map(kb => [kb.id, kb])).values()])

async function loadResources() {
  loading.value = true
  error.value = ''
  const results = await Promise.allSettled([listKnowledgeBases(), listMyOrganizations(), listSharedKnowledgeBases()])
  if (results[0].status === 'fulfilled') knowledgeBases.value = results[0].value.data || []
  else error.value = errorMessage(results[0].reason)
  if (results[2].status === 'fulfilled') sharedBases.value = results[2].value.data || []
  else error.value = errorMessage(results[2].reason)
  if (results[1].status === 'fulfilled') {
    const organizations = results[1].value.data?.organizations || []
    const projects = await Promise.allSettled(organizations.map((org: { id: string }) => listOrganizationSharedKnowledgeBases(org.id)))
    const found = projects.flatMap(result => result.status === 'fulfilled' && result.value.success ? result.value.data || [] : [])
    sharedBases.value = [...new Map([...sharedBases.value, ...found].map(item => [`${item.organization_id}:${item.knowledge_base.id}`, item])).values()]
  }
  loading.value = false
  loaded.value = true
}

function changeTab(value: 'drafts' | 'experience') {
  if (value === 'experience') experienceVisited.value = true
  void router.replace({ query: { ...route.query, tab: value === 'experience' ? 'experience' : undefined } })
}

function handleTabKey(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const next = event.key === 'Home' ? 'drafts' : event.key === 'End' ? 'experience' : tab.value === 'drafts' ? 'experience' : 'drafts'
  changeTab(next)
  document.getElementById(`writing-tab-${next}`)?.focus()
}

watch(tab, value => { if (value === 'experience') experienceVisited.value = true })
onMounted(loadResources)
</script>

<template>
  <main class="writing-shell">
    <header class="writing-header">
      <div class="writing-identity">
        <span class="writing-identity-mark" aria-hidden="true"><t-icon name="edit" size="22px" /></span>
        <div><h1>写作工作台</h1><p>基于个人或团队资料撰写研究稿，沉淀并复用写作经验</p></div>
      </div>
      <t-button variant="outline" @click="router.push({ path: '/platform/creatChat', query: { writing: 'choose' } })"><t-icon name="chat" />新对话选用经验</t-button>
    </header>

    <div class="writing-body">
      <t-alert v-if="error" class="writing-alert" theme="error" :message="error" close @close="error = ''" />
      <div class="writing-tabs" role="tablist" aria-label="写作工作台功能" @keydown="handleTabKey">
        <button id="writing-tab-drafts" type="button" role="tab" aria-controls="writing-panel-drafts" :aria-selected="tab === 'drafts'" :tabindex="tab === 'drafts' ? 0 : -1" :class="{ active: tab === 'drafts' }" @click="changeTab('drafts')"><t-icon name="file" />研究稿</button>
        <button id="writing-tab-experience" type="button" role="tab" aria-controls="writing-panel-experience" :aria-selected="tab === 'experience'" :tabindex="tab === 'experience' ? 0 : -1" :class="{ active: tab === 'experience' }" @click="changeTab('experience')"><t-icon name="bookmark" />写作经验</button>
      </div>

      <section v-show="tab === 'drafts'" id="writing-panel-drafts" role="tabpanel" aria-labelledby="writing-tab-drafts">
        <div v-if="!loaded" class="writing-loading" role="status"><t-loading size="small" />正在加载文稿与资料</div>
        <ResearchDraftEditor v-else :source-kb-id="sourceKbId" :selected-ids="selectedIds" :knowledge-bases="allBases" @refresh="loadResources" />
      </section>
      <section v-show="tab === 'experience'" id="writing-panel-experience" role="tabpanel" aria-labelledby="writing-tab-experience">
        <WritingLibraryBrowser v-if="experienceVisited" />
      </section>
    </div>
  </main>
</template>

<style scoped lang="less">
.writing-shell { height: 100%; overflow: auto; background: var(--td-bg-color-page); color: var(--td-text-color-primary); h1, p { margin: 0; } }
.writing-header { display: flex; align-items: center; justify-content: space-between; gap: 24px; padding: 36px 44px 28px; }
.writing-identity { display: flex; align-items: center; gap: 14px; min-width: 0; h1 { font-size: var(--app-text-display); font-weight: 600; letter-spacing: -.04em; line-height: 1.35; } p { margin-top: 7px; color: var(--td-text-color-secondary); font-size: var(--app-text-md); line-height: 1.7; } }
.writing-identity-mark { width: 48px; height: 48px; flex: none; display: grid; place-items: center; border-radius: var(--app-radius-panel); background: var(--td-brand-color); color: var(--td-text-color-anti); box-shadow: var(--app-shadow-sm); }
.writing-body { max-width: 1460px; margin: 0 auto; padding: 0 44px 44px; }
.writing-alert { margin-bottom: 20px; }
.writing-tabs { display: flex; gap: 8px; margin-bottom: 24px; padding-bottom: 16px; border-bottom: 1px solid var(--app-border-subtle); button { display: inline-flex; align-items: center; gap: 7px; min-height: 40px; padding: 8px 16px; border: 1px solid transparent; border-radius: var(--app-radius-md); background: transparent; color: var(--td-text-color-secondary); cursor: pointer; font: inherit; &:hover { background: var(--td-bg-color-container-hover); color: var(--td-text-color-primary); } &.active { background: var(--app-surface-raised); border-color: var(--app-border-subtle); color: var(--td-text-color-brand); box-shadow: var(--app-shadow-sm); font-weight: 600; } &:focus-visible { outline: 2px solid var(--td-text-color-link); outline-offset: 3px; } } }
.writing-loading { min-height: 280px; display: flex; align-items: center; justify-content: center; gap: 10px; color: var(--td-text-color-secondary); }
@media (max-width: 760px) { .writing-header { align-items: flex-start; flex-direction: column; padding: 24px 20px 20px; } .writing-body { padding: 0 20px 32px; } }
</style>
