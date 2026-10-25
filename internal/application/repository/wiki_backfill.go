package repository

import (
	"context"
	"errors"
	"strings"

	apperrors "github.com/Tencent/WeKnora/internal/errors"
	"github.com/Tencent/WeKnora/internal/types"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

// EnqueueWikiBackfillIfAbsent adds only missing Wiki work. A KB update lock
// serializes concurrent backfills and the SHARE-locked ordinary ingest writer.
// Claimed rows still own their dedup key and must never get another operation.
func (r *taskPendingOpsRepository) EnqueueWikiBackfillIfAbsent(ctx context.Context, op *types.TaskPendingOp, summarySlug string) (string, error) {
	if err := preparePendingOp(op); err != nil {
		return "", err
	}
	if op.TaskType != types.TypeWikiIngest || op.Scope != types.TaskScopeKnowledgeBase || op.Op != "ingest" || op.DedupKey == "" || summarySlug == "" {
		return "", apperrors.NewBadRequestError("无效的 Wiki 补建任务")
	}
	status := ""
	err := r.db.WithContext(ctx).Transaction(func(tx *gorm.DB) error {
		if tx.Dialector.Name() == "sqlite" {
			// Acquire SQLite's writer reservation BEFORE taking the read snapshot.
			// This does not change the KB or its updated_at; no source row is written.
			if err := tx.Exec("UPDATE knowledge_bases SET id = id WHERE id = ? AND tenant_id = ? AND deleted_at IS NULL", op.ScopeID, op.TenantID).Error; err != nil {
				return err
			}
		}
		query := tx.Where("id = ? AND tenant_id = ?", op.ScopeID, op.TenantID)
		if tx.Dialector.Name() == "postgres" {
			query = query.Clauses(clause.Locking{Strength: "UPDATE"})
		}
		var kb types.KnowledgeBase
		if err := query.Take(&kb).Error; err != nil {
			if errors.Is(err, gorm.ErrRecordNotFound) {
				return apperrors.NewNotFoundError("知识库不存在")
			}
			return err
		}
		if !kb.IsWikiEnabled() || kb.Type == types.KnowledgeBaseTypeFAQ {
			return apperrors.NewBadRequestError("仅支持已启用 Wiki 的普通文档资料库")
		}
		var tenant types.Tenant
		tenantQuery := tx.Select("id").Where("id = ?", op.TenantID)
		if tx.Dialector.Name() == "postgres" {
			tenantQuery = tenantQuery.Clauses(clause.Locking{Strength: "SHARE"})
		}
		if err := tenantQuery.Take(&tenant).Error; err != nil {
			if errors.Is(err, gorm.ErrRecordNotFound) {
				return apperrors.NewNotFoundError("工作空间不存在")
			}
			return err
		}
		var source types.Knowledge
		sourceQuery := tx.Where("id = ? AND tenant_id = ? AND knowledge_base_id = ?", op.DedupKey, op.TenantID, kb.ID)
		if tx.Dialector.Name() == "postgres" {
			sourceQuery = sourceQuery.Clauses(clause.Locking{Strength: "UPDATE"})
		}
		if err := sourceQuery.Take(&source).Error; err != nil {
			if errors.Is(err, gorm.ErrRecordNotFound) {
				return apperrors.NewNotFoundError("来源文档不存在")
			}
			return err
		}
		if source.ParseStatus != types.ParseStatusCompleted || source.EnableStatus != "enabled" || source.Type == types.KnowledgeTypeFAQ {
			return apperrors.NewBadRequestError("来源须已完成解析且启用")
		}
		// The service validates the exact material used by Wiki. Recheck that
		// original blocks still exist inside the scheduling transaction.
		var originals int64
		if err := tx.Model(&types.Chunk{}).Where("tenant_id = ? AND knowledge_base_id = ? AND knowledge_id = ? AND is_enabled = ?", op.TenantID, kb.ID, source.ID, true).
			Where("chunk_type IN ?", []string{types.ChunkTypeText, "", types.ChunkTypeImageOCR, types.ChunkTypeImageCaption}).
			Where("TRIM(content) <> '' OR TRIM(image_info) NOT IN ('', '[]', 'null')").Count(&originals).Error; err != nil {
			return err
		}
		if originals == 0 {
			return apperrors.NewBadRequestError("没有可供 Wiki 整理的原文内容")
		}
		var pending int64
		if err := tx.Model(&types.TaskPendingOp{}).Where("tenant_id = ? AND task_type = ? AND scope = ? AND scope_id = ? AND dedup_key = ?", op.TenantID, op.TaskType, op.Scope, op.ScopeID, op.DedupKey).Count(&pending).Error; err != nil {
			return err
		}
		if pending > 0 {
			status = types.WikiBackfillAlreadyQueued
			return nil
		}
		var page types.WikiPage
		pageErr := tx.Where("tenant_id = ? AND knowledge_base_id = ? AND slug = ?", op.TenantID, kb.ID, summarySlug).Take(&page).Error
		if pageErr != nil && !errors.Is(pageErr, gorm.ErrRecordNotFound) {
			return pageErr
		}
		if pageErr == nil && strings.TrimSpace(page.Content) != "" {
			for _, ref := range page.SourceRefs {
				if page.PageType != types.WikiPageTypeSummary {
					break
				}
				if strings.TrimSpace(strings.SplitN(ref, "|", 2)[0]) == source.ID {
					status = types.WikiBackfillAlreadyGenerated
					return nil
				}
			}
			// A conflicting summary must be inspected, never overwritten by a
			// request to fill missing material.
			return apperrors.NewConflictError("已有同名 Wiki 页面，但来源不匹配")
		}
		if err := tx.Create(op).Error; err != nil {
			return err
		}
		status = types.WikiBackfillQueued
		return nil
	})
	return status, err
}
