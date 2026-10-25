package types

// ReadOnlyKnowledgeTools restricts the dedicated source/Wiki assistant to
// retrieval. A nil list selects its defaults; an explicit empty list stays empty.
// Keep this server-side policy even when a built-in agent has saved overrides.
func ReadOnlyKnowledgeTools(requested []string) []string {
	defaults := []string{"wiki_search", "wiki_read_page", "search_knowledge", "read_document", "list_documents"}
	if requested == nil {
		return defaults
	}
	allowed := make(map[string]bool, len(defaults))
	for _, name := range defaults {
		allowed[name] = true
	}
	result := make([]string, 0, len(requested))
	for _, name := range requested {
		if allowed[name] {
			result = append(result, name)
			delete(allowed, name)
		}
	}
	return result
}
