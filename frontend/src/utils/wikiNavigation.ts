import { parseWikiToolReferences } from './wikiToolReferences'

type WikiEvent = { type?: string; tool_name?: string; tool_call_id?: string; output?: unknown; tool_data?: { found_kbs?: Record<string, unknown> } }

/** Resolve from this answer's evidence, never from the user's current chat selection. */
export function resolveWikiKnowledgeBaseId(slug: string, events: WikiEvent[] = [], routeKbId = ''): string {
  if (!slug) return ''
  const candidates = new Set<string>()
  for (const event of events) {
    if (event.type !== 'tool_call') continue
    const value = event.tool_data?.found_kbs?.[slug]
    for (const kbId of Array.isArray(value) ? value : [value]) {
      if (typeof kbId === 'string' && kbId) candidates.add(kbId)
    }
    for (const ref of parseWikiToolReferences(event.tool_name || '', event.output, event.tool_call_id)) {
      if (ref.slug === slug && ref.knowledgeBaseId) candidates.add(ref.knowledgeBaseId)
    }
  }
  // Multiple KBs can legitimately contain the same slug. Refuse to guess.
  if (candidates.size) return candidates.size === 1 ? [...candidates][0]! : ''
  return routeKbId
}

export function wikiSourceIds(refs: readonly string[] | null | undefined = []): string[] {
  return [...new Set((refs || []).filter(ref => typeof ref === 'string').map(ref => ref.split('|')[0]!.trim()).filter(Boolean))]
}

export type WikiSourceDocument = { id: string; knowledge_base_id: string; title?: string; file_name?: string }

/** Only API-verified original documents in this exact Wiki KB get source links. */
export function verifiedWikiSources(kbId: string, refs: readonly string[] | null | undefined, documents: WikiSourceDocument[]): WikiSourceDocument[] {
  if (!kbId) return []
  const byId = new Map(documents.filter(doc => doc.knowledge_base_id === kbId).map(doc => [doc.id, doc]))
  return wikiSourceIds(refs).flatMap(id => byId.has(id) ? [byId.get(id)!] : [])
}
