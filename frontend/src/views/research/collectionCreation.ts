import { selectInitialModelId, type ModelDefaultCandidate } from '../../utils/modelDefaults'

/** Use the current account's accessible defaults, as the native editor does. */
export function collectionCreationPayload(name: string, description: string, models: ModelDefaultCandidate[]) {
  if (!name.trim()) throw new Error('请填写资料集名称。')
  const embedding = selectInitialModelId(models, 'Embedding') || ''
  const summary = selectInitialModelId(models, 'KnowledgeQA') || ''
  const vision = selectInitialModelId(models, 'VLLM') || ''
  return {
    name: name.trim(), description: description.trim(), type: 'document' as const,
    embedding_model_id: embedding, summary_model_id: summary,
    vlm_config: { enabled: !!vision, model_id: vision },
    indexing_strategy: { vector_enabled: !!embedding, keyword_enabled: !!embedding, wiki_enabled: false, graph_enabled: false },
    chunking_config: { chunk_size: 512, chunk_overlap: 80, enable_parent_child: true, parent_chunk_size: 4096, child_chunk_size: 384, strategy: 'auto', separators: ['\n\n', '\n', '。', '！', '？', ';', '；'] },
  }
}
