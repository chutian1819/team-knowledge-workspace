package repository

import (
	"context"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/stretchr/testify/require"
	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

func wikiBackfillDB(t *testing.T) (*gorm.DB, interfaces.WikiBackfillPendingOps) {
	t.Helper()
	db, err := gorm.Open(sqlite.Open(filepath.Join(t.TempDir(), "backfill.db")+"?_busy_timeout=10000&_journal_mode=WAL"), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	require.NoError(t, err)
	sqlDB, err := db.DB()
	require.NoError(t, err)
	sqlDB.SetMaxOpenConns(8)
	t.Cleanup(func() { _ = sqlDB.Close() })
	require.NoError(t, db.Exec(knowledgeBasesTestDDL).Error)
	require.NoError(t, db.AutoMigrate(&types.Tenant{}, &types.Knowledge{}, &types.Chunk{}, &types.WikiPage{}, &types.TaskPendingOp{}))
	require.NoError(t, db.Create(&types.Tenant{ID: 1, Name: "Owner"}).Error)
	require.NoError(t, db.Create(&types.KnowledgeBase{ID: "kb", Name: "Originals", TenantID: 1, Type: "document", IndexingStrategy: types.IndexingStrategy{WikiEnabled: true}}).Error)
	require.NoError(t, db.Create(&types.Knowledge{ID: "doc", TenantID: 1, KnowledgeBaseID: "kb", Type: "file", ParseStatus: types.ParseStatusCompleted, EnableStatus: "enabled"}).Error)
	require.NoError(t, db.Create(&types.Chunk{ID: "chunk", TenantID: 1, KnowledgeBaseID: "kb", KnowledgeID: "doc", ChunkType: types.ChunkTypeText, Content: "Original evidence", IsEnabled: true}).Error)
	return db, NewTaskPendingOpsRepository(db).(interfaces.WikiBackfillPendingOps)
}

func wikiBackfillOp() *types.TaskPendingOp {
	return makePendingOp(types.TypeWikiIngest, types.TaskScopeKnowledgeBase, "kb", "ingest", "doc", []byte(`{"op":"ingest","knowledge_id":"doc"}`))
}

func TestWikiBackfillConcurrentRequestsKeepOneDurableOperation(t *testing.T) {
	db, repo := wikiBackfillDB(t)
	const requests = 12
	statuses := make([]string, requests)
	errs := make([]error, requests)
	var wg sync.WaitGroup
	start := make(chan struct{})
	for i := 0; i < requests; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			<-start
			statuses[i], errs[i] = repo.EnqueueWikiBackfillIfAbsent(context.Background(), wikiBackfillOp(), "summary/doc")
		}(i)
	}
	close(start)
	wg.Wait()
	queued := 0
	for i, status := range statuses {
		require.NoError(t, errs[i])
		if status == types.WikiBackfillQueued {
			queued++
		} else {
			require.Equal(t, types.WikiBackfillAlreadyQueued, status)
		}
	}
	require.Equal(t, 1, queued)
	var count int64
	require.NoError(t, db.Model(&types.TaskPendingOp{}).Count(&count).Error)
	require.EqualValues(t, 1, count)
	// Claiming is not completion: an HTTP retry must not create another row.
	require.NoError(t, db.Model(&types.TaskPendingOp{}).Where("dedup_key = ?", "doc").Update("claimed_at", time.Now()).Error)
	status, err := repo.EnqueueWikiBackfillIfAbsent(context.Background(), wikiBackfillOp(), "summary/doc")
	require.NoError(t, err)
	require.Equal(t, types.WikiBackfillAlreadyQueued, status)
	require.NoError(t, db.Model(&types.TaskPendingOp{}).Count(&count).Error)
	require.EqualValues(t, 1, count)
}

func TestWikiBackfillAtomicValidationFailsClosed(t *testing.T) {
	for _, tc := range []struct{ name, sql string }{
		{"disabled Wiki", `UPDATE knowledge_bases SET indexing_strategy = CAST('{"wiki_enabled":false}' AS BLOB)`},
		{"research only", `UPDATE knowledge_bases SET wiki_config = CAST('{"research_only":true}' AS BLOB)`},
		{"FAQ library", `UPDATE knowledge_bases SET type = 'faq'`},
		{"deleted KB", `UPDATE knowledge_bases SET deleted_at = CURRENT_TIMESTAMP`},
		{"deleted tenant", `UPDATE tenants SET deleted_at = CURRENT_TIMESTAMP`},
		{"deleted source", `UPDATE knowledges SET deleted_at = CURRENT_TIMESTAMP`},
		{"foreign source", `UPDATE knowledges SET knowledge_base_id = 'other'`},
		{"foreign tenant", `UPDATE knowledges SET tenant_id = 2`},
		{"source still processing", `UPDATE knowledges SET parse_status = 'processing'`},
		{"disabled source", `UPDATE knowledges SET enable_status = 'disabled'`},
		{"derived chunks only", `UPDATE chunks SET chunk_type = 'summary'`},
		{"disabled chunks", `UPDATE chunks SET is_enabled = false`},
		{"deleted chunks", `UPDATE chunks SET deleted_at = CURRENT_TIMESTAMP`},
		{"foreign chunks", `UPDATE chunks SET knowledge_base_id = 'other'`},
		{"empty original", `UPDATE chunks SET content = ''`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			db, repo := wikiBackfillDB(t)
			require.NoError(t, db.Exec(tc.sql).Error)
			_, err := repo.EnqueueWikiBackfillIfAbsent(context.Background(), wikiBackfillOp(), "summary/doc")
			require.Error(t, err)
			var count int64
			require.NoError(t, db.Model(&types.TaskPendingOp{}).Count(&count).Error)
			require.Zero(t, count)
		})
	}
}

func TestWikiBackfillRecognizesOnlyMatchingGeneratedSummary(t *testing.T) {
	for _, tc := range []struct {
		name, kind, ref string
		wantGenerated   bool
	}{
		{"generated original", types.WikiPageTypeSummary, "doc|Original", true},
		{"another source", types.WikiPageTypeSummary, "other|Original", false},
		{"manual analysis", types.WikiPageTypeSynthesis, "doc|Original", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			db, repo := wikiBackfillDB(t)
			page := &types.WikiPage{ID: "wiki", TenantID: 1, KnowledgeBaseID: "kb", Slug: "summary/doc", PageType: tc.kind, Content: "Existing page", SourceRefs: types.StringArray{tc.ref}}
			require.NoError(t, db.Create(page).Error)
			status, err := repo.EnqueueWikiBackfillIfAbsent(context.Background(), wikiBackfillOp(), "summary/doc")
			if tc.wantGenerated {
				require.NoError(t, err)
				require.Equal(t, types.WikiBackfillAlreadyGenerated, status)
			} else {
				require.Error(t, err)
			}
			var count int64
			require.NoError(t, db.Model(&types.TaskPendingOp{}).Count(&count).Error)
			require.Zero(t, count)
			var after types.WikiPage
			require.NoError(t, db.First(&after, "id = ?", page.ID).Error)
			require.Equal(t, page.Content, after.Content)
		})
	}
}
