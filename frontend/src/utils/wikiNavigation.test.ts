import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveWikiKnowledgeBaseId, wikiSourceIds, verifiedWikiSources } from './wikiNavigation'

const found = (value: unknown) => ({ type: 'tool_call', tool_data: { found_kbs: { 'concept/topic': value } } })

test('Wiki citations resolve only one KB recorded in this answer', () => {
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', [found(['kb-a'])]), 'kb-a')
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', [found('kb-a'), found(['kb-a'])]), 'kb-a')
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', [found(['kb-a', 'kb-b'])], 'kb-a'), '')
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', [found('kb-a'), found('kb-b')]), '')
})

test('Wiki tool payloads retain exact KB identity even without found_kbs metadata', () => {
  const event = { type: 'tool_call', tool_name: 'wiki_read_page', output: '<wiki_page><link>[[concept/topic|Topic]]</link><knowledge_base_id>kb-b</knowledge_base_id><content>Evidence</content></wiki_page>' }
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', [event]), 'kb-b')
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', [event, found('kb-a')]), '')
})

test('historical citations without KB evidence never choose an arbitrary current collection', () => {
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', []), '')
  assert.equal(resolveWikiKnowledgeBaseId('concept/topic', [], 'explicit-route-kb'), 'explicit-route-kb')
  assert.equal(resolveWikiKnowledgeBaseId('', [found('kb-a')]), '')
})

test('source links require the original ID and exact Wiki KB in the API response', () => {
  const docs = [
    { id: 'doc-a', knowledge_base_id: 'kb-a', title: 'Verified title' },
    { id: 'doc-b', knowledge_base_id: 'kb-b', title: 'Different KB' },
    { id: 'extra', knowledge_base_id: 'kb-a', title: 'Not a page source' },
  ]
  assert.deepEqual(verifiedWikiSources('kb-a', ['doc-a|Untrusted label', 'doc-b', 'deleted', 'doc-a'], docs), [docs[0]])
  assert.deepEqual(verifiedWikiSources('', ['doc-a'], docs), [])
  assert.deepEqual(wikiSourceIds(null), [])
  assert.deepEqual(wikiSourceIds(['doc-a|Title', ' doc-a ', '', 'doc-b']), ['doc-a', 'doc-b'])
})
