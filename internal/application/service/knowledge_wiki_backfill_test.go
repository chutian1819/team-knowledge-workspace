package service

import (
	"context"
	"encoding/json"
	"errors"
	"testing"

	"github.com/Tencent/WeKnora/internal/application/repository"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

func newWikiBackfillHarness(t *testing.T) *rebuildHarness {
	t.Helper()
	h := newRebuildHarness(t, true, true)
	h.kb.IndexingStrategy.WikiEnabled = true
	// These are the columns the atomic scheduler reads. Source and embedding
	// schemas are shared with the real index-preservation harness.
	require.NoError(t, h.db.Exec(`CREATE TABLE knowledge_bases (id TEXT PRIMARY KEY, tenant_id INTEGER, type TEXT, indexing_strategy TEXT, wiki_config TEXT, deleted_at DATETIME)`).Error)
	require.NoError(t, h.db.Exec(`INSERT INTO knowledge_bases (id,tenant_id,type,indexing_strategy) VALUES ('kb',7,'document',?)`, []byte(`{"wiki_enabled":true}`)).Error)
	require.NoError(t, h.db.AutoMigrate(&types.Tenant{}, &types.WikiPage{}, &types.TaskPendingOp{}))
	require.NoError(t, h.db.Create(&types.Tenant{ID: 7, Name: "Source owner"}).Error)
	require.NoError(t, h.db.Exec(`INSERT INTO embeddings (source_id,source_type,chunk_id,knowledge_id,knowledge_base_id,content,dimension,embedding,is_enabled) VALUES ('stored-vector',1,'chunk-text','doc','kb','existing index',2,'[0.25,0.75]',true)`).Error)
	h.svc.taskPendingRepo = repository.NewTaskPendingOpsRepository(h.db)
	h.svc.wikiRepo = repository.NewWikiPageRepository(h.db)
	return h
}

// No fields are masked: parse status, pending subtasks, embedding identities,
// chunk/index state, source versions and timestamps must all stay identical.
func wikiBackfillOriginalSnapshot(t *testing.T, h *rebuildHarness) string {
	t.Helper()
	var source []types.Knowledge
	var chunks []types.Chunk
	var versions []types.ResearchSourceVersion
	var embeddings []map[string]interface{}
	require.NoError(t, h.db.Order("id").Find(&source).Error)
	require.NoError(t, h.db.Order("id").Find(&chunks).Error)
	require.NoError(t, h.db.Order("id").Find(&versions).Error)
	require.NoError(t, h.db.Table("embeddings").Order("id").Find(&embeddings).Error)
	data, err := json.Marshal([]interface{}{source, chunks, versions, embeddings})
	require.NoError(t, err)
	return string(data)
}

func TestWikiBackfillPersistsOnceAndRetriesTriggerWithoutChangingOriginals(t *testing.T) {
	h := newWikiBackfillHarness(t)
	before := wikiBackfillOriginalSnapshot(t, h)
	h.queue.err = errors.New("queue unavailable after durable commit")
	first, err := h.svc.BackfillWikiIngest(h.ctx, "kb", "doc")
	require.NoError(t, err)
	require.Equal(t, types.WikiBackfillQueued, first.Status)
	require.True(t, first.TriggerRetryPending)
	require.Equal(t, "doc", first.KnowledgeID)
	require.Equal(t, "kb", first.KnowledgeBaseID)
	h.queue.err = nil
	retry, err := h.svc.BackfillWikiIngest(h.ctx, "kb", "doc")
	require.NoError(t, err)
	require.Equal(t, types.WikiBackfillAlreadyQueued, retry.Status)
	require.False(t, retry.TriggerRetryPending)
	require.Equal(t, 2, h.queue.calls)
	require.Equal(t, types.TypeWikiIngest, h.queue.task.Type())
	var ops []types.TaskPendingOp
	require.NoError(t, h.db.Find(&ops).Error)
	require.Len(t, ops, 1)
	require.Equal(t, "doc", ops[0].DedupKey)
	require.EqualValues(t, 7, ops[0].TenantID)
	var payload WikiPendingOp
	require.NoError(t, json.Unmarshal(ops[0].Payload, &payload))
	require.True(t, payload.Standalone, "Wiki-only backfill must not own a parser finalizing slot")
	require.Zero(t, h.embedder.calls)
	require.Equal(t, before, wikiBackfillOriginalSnapshot(t, h))
}

func TestWikiBackfillExistingSummaryReportsFreshnessWithoutOverwriting(t *testing.T) {
	for _, tc := range []struct {
		name    string
		current bool
		status  string
	}{
		{"matching exact original snapshot", true, types.WikiPageStatusPublished},
		{"legacy snapshot needs review", false, types.WikiPageStatusPublished},
		{"archived page is not current evidence", true, types.WikiPageStatusArchived},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := newWikiBackfillHarness(t)
			_, _, fingerprint, err := wikiSourceMaterial(h.ctx, h.svc.chunkRepo, 7, "kb", "doc")
			require.NoError(t, err)
			page := &types.WikiPage{ID: "summary", TenantID: 7, KnowledgeBaseID: "kb", Slug: "summary/doc", PageType: types.WikiPageTypeSummary, Status: tc.status, Content: "Existing Wiki content", SourceRefs: types.StringArray{"doc|Original evidence"}}
			if tc.current {
				page.PageMetadata = types.WithWikiSourceFingerprints(nil, map[string]string{"doc": "immutable-file-hash@" + fingerprint})
			}
			require.NoError(t, h.db.Create(page).Error)
			before := wikiBackfillOriginalSnapshot(t, h)
			result, err := h.svc.BackfillWikiIngest(h.ctx, "kb", "doc")
			require.NoError(t, err)
			require.Equal(t, types.WikiBackfillAlreadyGenerated, result.Status)
			require.Equal(t, !tc.current || tc.status != types.WikiPageStatusPublished, result.NeedsRefresh)
			require.Zero(t, h.queue.calls)
			require.Zero(t, h.embedder.calls)
			var count int64
			require.NoError(t, h.db.Model(&types.TaskPendingOp{}).Count(&count).Error)
			require.Zero(t, count)
			var after types.WikiPage
			require.NoError(t, h.db.First(&after, "id = ?", page.ID).Error)
			require.Equal(t, page.Content, after.Content)
			require.Equal(t, page.Version, after.Version)
			require.Equal(t, before, wikiBackfillOriginalSnapshot(t, h))
		})
	}
}

func TestWikiBackfillServiceRejectsUnsafeSourcesAndMissingPermission(t *testing.T) {
	for _, tc := range []struct {
		name   string
		change func(*testing.T, *rebuildHarness)
	}{
		{"Wiki disabled", func(t *testing.T, h *rebuildHarness) { h.kb.IndexingStrategy.WikiEnabled = false }},
		{"ResearchOnly", func(t *testing.T, h *rebuildHarness) { h.kb.WikiConfig = &types.WikiConfig{ResearchOnly: true} }},
		{"FAQ", func(t *testing.T, h *rebuildHarness) { h.kb.Type = types.KnowledgeBaseTypeFAQ }},
		{"cross KB source", func(t *testing.T, h *rebuildHarness) {
			require.NoError(t, h.db.Exec(`UPDATE knowledges SET knowledge_base_id = 'other'`).Error)
		}},
		{"deleted source", func(t *testing.T, h *rebuildHarness) {
			require.NoError(t, h.db.Exec(`UPDATE knowledges SET deleted_at = CURRENT_TIMESTAMP`).Error)
		}},
		{"incomplete source", func(t *testing.T, h *rebuildHarness) {
			require.NoError(t, h.db.Exec(`UPDATE knowledges SET parse_status = 'processing'`).Error)
		}},
		{"disabled source", func(t *testing.T, h *rebuildHarness) {
			require.NoError(t, h.db.Exec(`UPDATE knowledges SET enable_status = 'disabled'`).Error)
		}},
		{"derived only", func(t *testing.T, h *rebuildHarness) {
			require.NoError(t, h.db.Exec(`UPDATE chunks SET chunk_type = 'summary'`).Error)
		}},
		{"empty original", func(t *testing.T, h *rebuildHarness) {
			require.NoError(t, h.db.Exec(`UPDATE chunks SET content = '', image_info = ''`).Error)
		}},
		{"no write grant", func(t *testing.T, h *rebuildHarness) {
			h.ctx = types.WithCaller(context.Background(), types.Caller{TenantID: 7, UserID: "reader", Role: types.TenantRoleViewer})
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := newWikiBackfillHarness(t)
			tc.change(t, h)
			before := wikiBackfillOriginalSnapshot(t, h)
			_, err := h.svc.BackfillWikiIngest(h.ctx, "kb", "doc")
			require.Error(t, err)
			require.Zero(t, h.queue.calls)
			require.Zero(t, h.embedder.calls)
			var count int64
			require.NoError(t, h.db.Model(&types.TaskPendingOp{}).Count(&count).Error)
			require.Zero(t, count)
			require.Equal(t, before, wikiBackfillOriginalSnapshot(t, h))
		})
	}
}
