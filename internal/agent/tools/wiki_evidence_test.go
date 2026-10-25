package tools

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

type verifiedWikiFixture struct {
	*fakeWikiPageService
	hashes map[string]string
	calls  map[string]int
	fail   bool
}

func (s *verifiedWikiFixture) WikiSourceFingerprint(_ context.Context, _ uint64, _, id, fileHash string) (string, error) {
	s.calls[id]++
	if s.fail {
		return "", errors.New("source storage unavailable")
	}
	if fileHash != "" {
		return fileHash + "@" + s.hashes[id], nil
	}
	return s.hashes[id], nil
}

func evidencePage(slug string, ids ...string) *types.WikiPage {
	page := newTestWikiPage("kb-1", slug)
	page.SourceRefs = append(types.StringArray(nil), ids...)
	fingerprints := map[string]string{}
	for _, id := range ids {
		fingerprints[id] = "old-" + id
	}
	page.PageMetadata = types.WithWikiSourceFingerprints(nil, fingerprints)
	page.Content = "PRIVATE_BODY_" + slug
	page.Summary = "PRIVATE_SUMMARY_" + slug
	return page
}

func TestWikiReadAndSearchRejectUnsafeEvidence(t *testing.T) {
	for _, variant := range []string{"mixed_scope", "source_deleted", "source_processing", "source_disabled", "source_moved", "source_changed", "file_replaced", "retract_window", "legacy", "uncited", "draft", "verification_error"} {
		t.Run(variant, func(t *testing.T) {
			page := evidencePage("concept/secret", "doc-a", "doc-b")
			knowledge := &mapKnowledgeService{docs: map[string]*types.Knowledge{
				"doc-a": {ID: "doc-a", KnowledgeBaseID: "kb-1", ParseStatus: types.ParseStatusCompleted, EnableStatus: "enabled"},
				"doc-b": {ID: "doc-b", KnowledgeBaseID: "kb-1", ParseStatus: types.ParseStatusCompleted, EnableStatus: "enabled"},
			}}
			fixture := &verifiedWikiFixture{fakeWikiPageService: &fakeWikiPageService{
				pages:         map[string]*types.WikiPage{wikiPageKey("kb-1", page.Slug): page},
				searchResults: map[string][]*types.WikiPage{"kb-1": {page}},
			}, hashes: map[string]string{"doc-a": "old-doc-a", "doc-b": "old-doc-b"}, calls: map[string]int{}}
			scopes := []WikiScope{{KnowledgeBaseID: "kb-1", KnowledgeIDs: []string{"doc-a", "doc-b"}}}
			switch variant {
			case "mixed_scope":
				scopes[0].KnowledgeIDs = []string{"doc-a"}
			case "source_deleted":
				delete(knowledge.docs, "doc-b")
			case "source_processing":
				knowledge.docs["doc-b"].ParseStatus = types.ParseStatusProcessing
			case "source_disabled":
				knowledge.docs["doc-b"].EnableStatus = "disabled"
			case "source_moved":
				knowledge.docs["doc-b"].KnowledgeBaseID = "other-kb"
			case "file_replaced":
				knowledge.docs["doc-b"].FileHash = "new-original-file"
			case "source_changed":
				fixture.hashes["doc-b"] = "new-doc-b"
			case "retract_window":
				page.SourceRefs = types.StringArray{"doc-a"} // old body/snapshot still includes B
			case "legacy":
				page.PageMetadata = nil
			case "uncited":
				page.SourceRefs = nil
			case "draft":
				page.Status = types.WikiPageStatusDraft
			case "verification_error":
				fixture.fail = true
			}
			read := NewWikiReadPageTool(fixture, knowledge, scopes, nil, WikiEvidenceOptions{RequireFreshEvidence: true})
			result, err := read.Execute(context.Background(), json.RawMessage(`{"slugs":["concept/secret"]}`))
			require.NoError(t, err, "failure must be a recoverable tool result")
			require.False(t, result.Success)
			require.Contains(t, result.Error, "original")
			require.NotContains(t, result.Output, "PRIVATE_")
			search := NewWikiSearchTool(fixture, knowledge, scopes, nil, WikiEvidenceOptions{RequireFreshEvidence: true})
			result, err = search.Execute(context.Background(), json.RawMessage(`{"query":"secret"}`))
			require.NoError(t, err)
			require.True(t, result.Success)
			require.NotContains(t, result.Output, "PRIVATE_")
			if variant == "mixed_scope" || variant == "legacy" || variant == "uncited" {
				require.Empty(t, fixture.calls, "cheap evidence/scope guards must run before source loading")
			}
		})
	}
}

func TestWikiNeighborUsesSameScopeAndFreshnessAndCachesSources(t *testing.T) {
	page := evidencePage("concept/main", "doc-a")
	neighbor := evidencePage("concept/outside", "doc-b")
	stale := evidencePage("concept/stale", "doc-c")
	good := evidencePage("concept/good", "doc-a")
	page.OutLinks = []string{neighbor.Slug, stale.Slug, good.Slug}
	fixture := &verifiedWikiFixture{fakeWikiPageService: &fakeWikiPageService{pages: map[string]*types.WikiPage{}}, hashes: map[string]string{"doc-a": "old-doc-a", "doc-b": "old-doc-b", "doc-c": "new-doc-c"}, calls: map[string]int{}}
	for _, p := range []*types.WikiPage{page, neighbor, stale, good} {
		fixture.pages[wikiPageKey("kb-1", p.Slug)] = p
	}
	knowledge := &mapKnowledgeService{docs: map[string]*types.Knowledge{}}
	for _, id := range []string{"doc-a", "doc-b", "doc-c"} {
		knowledge.docs[id] = &types.Knowledge{ID: id, KnowledgeBaseID: "kb-1", ParseStatus: types.ParseStatusCompleted, EnableStatus: "enabled"}
	}
	tool := NewWikiReadPageTool(fixture, knowledge, []WikiScope{{KnowledgeBaseID: "kb-1", KnowledgeIDs: []string{"doc-a", "doc-c"}}}, nil, WikiEvidenceOptions{RequireFreshEvidence: true})
	result, err := tool.Execute(context.Background(), json.RawMessage(`{"slugs":["concept/main","concept/good"]}`))
	require.NoError(t, err)
	require.True(t, result.Success)
	require.Contains(t, result.Output, good.Summary)
	require.NotContains(t, result.Output, neighbor.Summary)
	require.NotContains(t, result.Output, stale.Summary)
	require.Equal(t, 1, fixture.calls["doc-a"])
	require.Zero(t, fixture.calls["doc-b"])
	// The next tool call rechecks source state, even on the same tool instance.
	fixture.hashes["doc-a"] = "changed"
	result, err = tool.Execute(context.Background(), json.RawMessage(`{"slugs":["concept/main"]}`))
	require.NoError(t, err)
	require.False(t, result.Success)
}

func TestWikiScopeRequiresEverySourceButUnionsDocumentAndTagTargets(t *testing.T) {
	page := evidencePage("concept/mixed", "doc-a", "doc-b")
	scope := WikiScope{KnowledgeBaseID: "kb-1", KnowledgeIDs: []string{"doc-a"}, TagIDs: []string{"selected"}}
	allowed, err := pagePassesWikiScope(context.Background(), page, scope, func(_ context.Context, ids []string) (map[string][]*types.KnowledgeTag, error) {
		require.Equal(t, []string{"doc-b"}, ids)
		return map[string][]*types.KnowledgeTag{"doc-b": {testKnowledgeTag("selected")}}, nil
	})
	require.NoError(t, err)
	require.True(t, allowed)
	page.SourceRefs = append(page.SourceRefs, "doc-c")
	allowed, err = pagePassesWikiScope(context.Background(), page, scope, func(context.Context, []string) (map[string][]*types.KnowledgeTag, error) {
		return map[string][]*types.KnowledgeTag{"doc-b": {testKnowledgeTag("selected")}}, nil
	})
	require.NoError(t, err)
	require.False(t, allowed)
}

func TestWikiEvidenceBoundsDistinctSourceWork(t *testing.T) {
	fixture := &verifiedWikiFixture{fakeWikiPageService: &fakeWikiPageService{}, hashes: map[string]string{}, calls: map[string]int{}}
	knowledge := &mapKnowledgeService{docs: map[string]*types.Knowledge{}}
	checker := newWikiEvidenceChecker(fixture, knowledge)
	for i := 0; i <= wikiEvidenceMaxSourcesPerCall; i++ {
		id := fmt.Sprintf("doc-%d", i)
		fixture.hashes[id] = "old-" + id
		knowledge.docs[id] = &types.Knowledge{ID: id, KnowledgeBaseID: "kb-1", ParseStatus: types.ParseStatusCompleted, EnableStatus: "enabled"}
		fresh, err := checker.current(context.Background(), evidencePage("concept/x", id))
		require.NoError(t, err)
		require.Equal(t, i < wikiEvidenceMaxSourcesPerCall, fresh)
	}
	require.Len(t, fixture.calls, wikiEvidenceMaxSourcesPerCall)
	require.False(t, strings.Contains(wikiEvidenceFallback, "PRIVATE_"))
}

func TestWikiManualPagesRemainReadableOnlyOutsideFreshEvidenceMode(t *testing.T) {
	page := newTestWikiPage("kb-1", "manual/analysis")
	page.Content, page.Summary = "MANUAL_BODY", "MANUAL_SUMMARY"
	page.SourceRefs, page.PageMetadata = nil, nil
	neighbor := newTestWikiPage("kb-1", "manual/neighbor")
	neighbor.Summary, neighbor.SourceRefs, neighbor.PageMetadata = "MANUAL_NEIGHBOR_SUMMARY", nil, nil
	page.OutLinks = []string{neighbor.Slug}
	fixture := &fakeWikiPageService{
		pages:         map[string]*types.WikiPage{wikiPageKey("kb-1", page.Slug): page, wikiPageKey("kb-1", neighbor.Slug): neighbor},
		searchResults: map[string][]*types.WikiPage{"kb-1": {page}},
	}
	for _, tc := range []struct {
		name       string
		opts       []WikiEvidenceOptions
		scope      WikiScope
		wantManual bool
	}{
		{"existing Wiki agent default", nil, WikiScope{KnowledgeBaseID: "kb-1"}, true},
		{"explicit authoring mode", []WikiEvidenceOptions{{RequireFreshEvidence: false}}, WikiScope{KnowledgeBaseID: "kb-1"}, true},
		{"source verified assistant", []WikiEvidenceOptions{{RequireFreshEvidence: true}}, WikiScope{KnowledgeBaseID: "kb-1"}, false},
		{"document scope still requires provenance", nil, WikiScope{KnowledgeBaseID: "kb-1", KnowledgeIDs: []string{"doc-a"}}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			scopes := []WikiScope{tc.scope}
			read := NewWikiReadPageTool(fixture, nil, scopes, nil, tc.opts...)
			result, err := read.Execute(context.Background(), json.RawMessage(`{"slugs":["manual/analysis"]}`))
			require.NoError(t, err)
			require.Equal(t, tc.wantManual, result.Success)
			require.Equal(t, tc.wantManual, strings.Contains(result.Output, "MANUAL_BODY"))
			require.Equal(t, tc.wantManual, strings.Contains(result.Output, "MANUAL_NEIGHBOR_SUMMARY"))
			search := NewWikiSearchTool(fixture, nil, scopes, nil, tc.opts...)
			result, err = search.Execute(context.Background(), json.RawMessage(`{"query":"analysis"}`))
			require.NoError(t, err)
			require.Equal(t, tc.wantManual, strings.Contains(result.Output, "MANUAL_SUMMARY"))
		})
	}
}

func TestWikiLegacyModeStillRequiresAllSourcesWithinDocumentScope(t *testing.T) {
	page := evidencePage("concept/mixed", "doc-a", "doc-b")
	fixture := &fakeWikiPageService{
		pages:         map[string]*types.WikiPage{wikiPageKey("kb-1", page.Slug): page},
		searchResults: map[string][]*types.WikiPage{"kb-1": {page}},
	}
	scopes := []WikiScope{{KnowledgeBaseID: "kb-1", KnowledgeIDs: []string{"doc-a"}}}
	read := NewWikiReadPageTool(fixture, nil, scopes, nil)
	result, err := read.Execute(context.Background(), json.RawMessage(`{"slugs":["concept/mixed"]}`))
	require.NoError(t, err)
	require.False(t, result.Success)
	require.NotContains(t, result.Output, "PRIVATE_")
	search := NewWikiSearchTool(fixture, nil, scopes, nil)
	result, err = search.Execute(context.Background(), json.RawMessage(`{"query":"mixed"}`))
	require.NoError(t, err)
	require.NotContains(t, result.Output, "PRIVATE_")
}
