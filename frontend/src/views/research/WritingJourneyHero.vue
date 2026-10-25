<script setup lang="ts">
import type { WritingJourneyAction } from './writingJourney'
defineProps<{ disabled?: boolean; sharingEnabled?: boolean }>()
const emit = defineEmits<{ action: [value: WritingJourneyAction] }>()
</script>
<template>
  <nav class="writing-shortcuts" aria-label="写作与经验">
    <t-button variant="outline" :disabled="disabled" @click="emit('action', 'learn')"><t-icon name="edit" />写作与复盘</t-button>
    <t-button variant="text" :disabled="disabled" @click="emit('action', 'library')">写作经验库</t-button>
    <t-button variant="text" :disabled="disabled" @click="emit('action', 'review')">审阅候选</t-button>
    <t-button variant="text" :disabled="disabled" @click="emit('action', 'reuse')">新对话选用经验</t-button>
    <t-button v-if="sharingEnabled" variant="text" :disabled="disabled" @click="emit('action', 'share')">挑选经验并分享</t-button>
  </nav>
</template>
<style scoped lang="less">
.writing-shortcuts { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 24px; padding-bottom: 20px; border-bottom: 1px solid var(--app-border-subtle); :deep(.t-button__text) { display: inline-flex; align-items: center; gap: 6px; } }
</style>
