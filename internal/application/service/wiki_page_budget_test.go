package service

import (
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

func TestWikiPageBudgetIncludesSummaryAndPrioritizesExistingCandidates(t *testing.T) {
	entities := []extractedItem{{Slug: "entity/new-b"}, {Slug: "entity/old"}, {Slug: "entity/new-a"}}
	concepts := []extractedItem{{Slug: "concept/new"}}
	keptEntities, keptConcepts, limited := limitWikiCandidates(entities, concepts, 3, map[string]bool{"entity/old": true})
	require.True(t, limited)
	require.Len(t, keptEntities, 1)
	require.Equal(t, "entity/old", keptEntities[0].Slug)
	require.Len(t, keptConcepts, 1)
	require.Equal(t, "concept/new", keptConcepts[0].Slug)
	keptEntities, keptConcepts, limited = limitWikiCandidates(entities, concepts, 1, nil)
	require.True(t, limited)
	require.Empty(t, keptEntities)
	require.Empty(t, keptConcepts)
	keptEntities, keptConcepts, limited = limitWikiCandidates(entities, concepts, 0, nil)
	require.False(t, limited)
	require.Equal(t, entities, keptEntities)
	require.Equal(t, concepts, keptConcepts)
}

func TestWikiReducePageBudgetCannotLeaveDestructiveHalfOfReparse(t *testing.T) {
	updates := map[string][]SlugUpdate{
		"summary/doc":            {{KnowledgeID: "doc", Type: "summary"}},
		"concept/a":              {{KnowledgeID: "doc", Type: types.WikiPageTypeConcept}},
		"concept/b":              {{KnowledgeID: "doc", Type: types.WikiPageTypeConcept}},
		"concept/omitted":        {{KnowledgeID: "doc", Type: "retract"}, {KnowledgeID: "doc", Type: types.WikiPageTypeConcept}},
		"concept/deleted-source": {{KnowledgeID: "deleted-doc", Type: "retract"}},
		"summary/other":          {{KnowledgeID: "other", Type: "summary"}},
	}
	limited := limitWikiReduceUpdates(updates, 3)
	require.Contains(t, limited, "summary/doc")
	require.Contains(t, limited, "concept/a")
	require.Contains(t, limited, "concept/b")
	require.NotContains(t, limited, "concept/omitted")
	require.Contains(t, limited, "concept/deleted-source", "deleting a source must still clean up its old contribution")
	require.Contains(t, limited, "summary/other", "budget is per source, not shared across a batch")
}

func TestWikiBatchCopiesConfiguredPerSourcePageBudget(t *testing.T) {
	s := &wikiIngestService{}
	batch := s.newWikiBatchContext("kb", &types.WikiConfig{MaxPagesPerIngest: 3})
	require.Equal(t, 3, batch.MaxPagesPerIngest)
	require.Zero(t, s.newWikiBatchContext("kb", nil).MaxPagesPerIngest)
}
