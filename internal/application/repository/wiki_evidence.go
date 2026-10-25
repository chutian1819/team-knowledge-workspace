package repository

import (
	"context"

	"github.com/Tencent/WeKnora/internal/types"
)

// ListWikiEvidenceChunks bounds the source verification query and excludes
// derived material at the store boundary. The caller requests one extra row
// so overflow fails closed rather than hashing a truncated document.
func (r *chunkRepository) ListWikiEvidenceChunks(ctx context.Context, tenantID uint64, kbID, knowledgeID string, limit int) ([]*types.Chunk, error) {
	var chunks []*types.Chunk
	err := r.db.WithContext(ctx).
		Select("id", "tenant_id", "knowledge_base_id", "knowledge_id", "chunk_type", "chunk_index", "parent_chunk_id", "content", "content_revision", "is_enabled", "image_info").
		Where("tenant_id = ? AND knowledge_base_id = ? AND knowledge_id = ? AND is_enabled = ?", tenantID, kbID, knowledgeID, true).
		Where("chunk_type IN ?", []string{"", types.ChunkTypeText, types.ChunkTypeImageOCR, types.ChunkTypeImageCaption}).
		Order("id ASC").Limit(limit).Find(&chunks).Error
	return chunks, err
}
