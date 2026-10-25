import assert from 'node:assert/strict'
import test from 'node:test'
import { collectionCreationPayload } from './collectionCreation'

test('simple collection creation uses accessible active defaults and keeps automatic wiki off', () => {
  const payload = collectionCreationPayload('  行业研究  ', '  资料  ', [
    { id: 'disabled', type: 'Embedding', status: 'inactive', is_default: true },
    { id: 'fallback', type: 'Embedding', status: 'active' },
    { id: 'embed', type: 'Embedding', status: 'active', is_default: true },
    { id: 'chat', type: 'KnowledgeQA', status: 'active' },
    { id: 'vision', type: 'VLLM', status: 'active' },
  ])
  assert.equal(payload.name, '行业研究')
  assert.equal(payload.embedding_model_id, 'embed')
  assert.equal(payload.summary_model_id, 'chat')
  assert.equal(payload.vlm_config.model_id, 'vision')
  assert.equal(payload.indexing_strategy.wiki_enabled, false)
})

test('accounts without configured models can collect text without creating an unusable vector index', () => {
  const payload = collectionCreationPayload('资料', '', [])
  assert.equal(payload.indexing_strategy.vector_enabled, false)
  assert.equal(payload.indexing_strategy.keyword_enabled, false)
  assert.equal(payload.vlm_config.enabled, false)
  assert.throws(() => collectionCreationPayload(' ', '', []), /名称/)
})
