package service

import (
	"sort"

	"github.com/Tencent/WeKnora/internal/types"
)

// The budget is per source document and includes its summary. Index/folder
// maintenance and removal of genuinely deleted source contributions are not
// new content proposals. Zero preserves the historical unlimited behavior.
func limitWikiCandidates(entities, concepts []extractedItem, maxPages int, old map[string]bool) ([]extractedItem, []extractedItem, bool) {
	if maxPages <= 0 {
		return entities, concepts, false
	}
	available := maxPages - 1 // reserve the source summary
	type candidate struct {
		item   extractedItem
		entity bool
	}
	var items []candidate
	for _, item := range entities {
		if item.Slug != "" {
			items = append(items, candidate{item, true})
		}
	}
	for _, item := range concepts {
		if item.Slug != "" {
			items = append(items, candidate{item, false})
		}
	}
	sort.SliceStable(items, func(i, j int) bool {
		if old[items[i].item.Slug] != old[items[j].item.Slug] {
			return old[items[i].item.Slug]
		}
		return items[i].item.Slug < items[j].item.Slug
	})
	seen := map[string]bool{}
	var keptEntities, keptConcepts []extractedItem
	limited := false
	for _, candidate := range items {
		slug := candidate.item.Slug
		if !seen[slug] && len(seen) >= available {
			limited = true
			continue
		}
		seen[slug] = true
		if candidate.entity {
			keptEntities = append(keptEntities, candidate.item)
		} else {
			keptConcepts = append(keptConcepts, candidate.item)
		}
	}
	return keptEntities, keptConcepts, limited
}

// Defense in depth after identity remapping: count distinct materialized page
// slugs per document, not the number of updates (a reparse has retract+add).
func limitWikiReduceUpdates(updates map[string][]SlugUpdate, maxPages int) map[string][]SlugUpdate {
	if maxPages <= 0 {
		return updates
	}
	byDocument := map[string]map[string]bool{}
	for slug, list := range updates {
		for _, update := range list {
			if update.Type != "summary" && update.Type != types.WikiPageTypeEntity && update.Type != types.WikiPageTypeConcept {
				continue
			}
			if byDocument[update.KnowledgeID] == nil {
				byDocument[update.KnowledgeID] = map[string]bool{}
			}
			byDocument[update.KnowledgeID][slug] = update.Type == "summary"
		}
	}
	omitted := map[string]map[string]bool{}
	for id, slugs := range byDocument {
		ordered := make([]string, 0, len(slugs))
		for slug := range slugs {
			ordered = append(ordered, slug)
		}
		sort.Slice(ordered, func(i, j int) bool {
			if slugs[ordered[i]] != slugs[ordered[j]] {
				return slugs[ordered[i]]
			}
			return ordered[i] < ordered[j]
		})
		for i := maxPages; i < len(ordered); i++ {
			if omitted[id] == nil {
				omitted[id] = map[string]bool{}
			}
			omitted[id][ordered[i]] = true
		}
	}
	result := map[string][]SlugUpdate{}
	for slug, list := range updates {
		for _, update := range list {
			// Do not leave a reparse's retract behind after omitting its add.
			if !omitted[update.KnowledgeID][slug] {
				result[slug] = append(result[slug], update)
			}
		}
	}
	return result
}
