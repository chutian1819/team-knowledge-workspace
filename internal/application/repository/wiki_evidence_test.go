package repository

import (
	"context"
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
)

func TestWikiEvidenceQueryExcludesDerivedDisabledAndForeignChunks(t *testing.T) {
	db, err := gorm.Open(sqlite.Open(":memory:"), &gorm.Config{})
	require.NoError(t, err)
	require.NoError(t, db.Exec(`CREATE TABLE chunks (
id TEXT PRIMARY KEY, tenant_id INTEGER, knowledge_base_id TEXT, knowledge_id TEXT,
chunk_type TEXT, chunk_index INTEGER, parent_chunk_id TEXT, content TEXT,
content_revision INTEGER, is_enabled BOOLEAN, image_info TEXT, deleted_at DATETIME)`).Error)
	for _, row := range []struct {
		id, kind, kb string
		enabled      bool
	}{
		{"1", "text", "kb", true}, {"2", "image_ocr", "kb", true}, {"3", "image_caption", "kb", true},
		{"4", "summary", "kb", true}, {"5", "wiki_page", "kb", true}, {"6", "text", "kb", false}, {"7", "text", "foreign", true},
	} {
		require.NoError(t, db.Exec("INSERT INTO chunks(id, tenant_id, knowledge_base_id, knowledge_id, chunk_type, is_enabled) VALUES (?, 1, ?, 'doc', ?, ?)", row.id, row.kb, row.kind, row.enabled).Error)
	}
	repo := &chunkRepository{db: db}
	chunks, err := repo.ListWikiEvidenceChunks(context.Background(), 1, "kb", "doc", 2)
	require.NoError(t, err)
	require.Len(t, chunks, 2, "the SQL row budget must apply before materialization")
	chunks, err = repo.ListWikiEvidenceChunks(context.Background(), 1, "kb", "doc", 10)
	require.NoError(t, err)
	require.Len(t, chunks, 3)
	require.Equal(t, types.ChunkTypeImageCaption, chunks[2].ChunkType)
	chunks, err = repo.ListWikiEvidenceChunks(context.Background(), 2, "kb", "doc", 10)
	require.NoError(t, err)
	require.Empty(t, chunks)
}
