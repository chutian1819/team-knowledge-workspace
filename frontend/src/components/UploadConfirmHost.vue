<script setup lang="ts">
import { defineAsyncComponent, ref, watch } from 'vue'
const UploadConfirmDialog = defineAsyncComponent(() => import('@/views/knowledge/components/UploadConfirmDialog.vue'))
import { useUploadConfirmStore } from '@/stores/uploadConfirm'

const uploadConfirmStore = useUploadConfirmStore()
// Mount once after the first request; retain closing transitions and dialog state.
const requested = ref(false)
watch(() => uploadConfirmStore.visible, visible => { if (visible) requested.value = true }, { immediate: true })

const handleConfirm = (payload: Parameters<typeof uploadConfirmStore.resolveConfirm>[0]) => {
  uploadConfirmStore.resolveConfirm(payload)
}

const handleCancel = () => {
  uploadConfirmStore.rejectConfirm()
}
</script>

<template>
  <UploadConfirmDialog
    v-if="requested"
    v-model:visible="uploadConfirmStore.visible"
    :mode="uploadConfirmStore.mode"
    :kb-info="uploadConfirmStore.kbInfo"
    :files="uploadConfirmStore.files"
    :urls="uploadConfirmStore.urls"
    :tag-ids="uploadConfirmStore.tagIds"
    :manual-preview="uploadConfirmStore.manual"
    :reparse-preview="uploadConfirmStore.reparse"
    :accept-file-types="uploadConfirmStore.acceptFileTypes"
    :supported-file-types="uploadConfirmStore.supportedFileTypes"
    :target-folder="uploadConfirmStore.targetFolder"
    :folder-options="uploadConfirmStore.folderOptions"
    @confirm="handleConfirm"
    @cancel="handleCancel"
  />
</template>
