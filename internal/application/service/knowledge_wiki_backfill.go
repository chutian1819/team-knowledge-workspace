package service

import (
	"context"
	"strings"

	"github.com/Tencent/WeKnora/internal/application/access"
	apperrors "github.com/Tencent/WeKnora/internal/errors"
	"github.com/Tencent/WeKnora/internal/logger"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
)

var _ interfaces.WikiIngestBackfiller = (*knowledgeService)(nil)

func (s *knowledgeService) BackfillWikiIngest(ctx context.Context, kbID, knowledgeID string) (*types.WikiBackfillResult, error) {
	kb, err := s.indexRebuildKB(ctx, kbID, true)
	if err != nil {
		return nil, err
	}
	if !kb.IsWikiEnabled() || kb.Type == types.KnowledgeBaseTypeFAQ {
		return nil, apperrors.NewBadRequestError("仅支持已启用 Wiki 的普通文档资料库")
	}
	ctx = types.WithExecutionTenant(ctx, kb.TenantID)
	source, err := s.repo.GetKnowledgeByID(ctx, kb.TenantID, knowledgeID)
	if err != nil || source == nil || source.DeletedAt.Valid || source.KnowledgeBaseID != kb.ID || source.TenantID != kb.TenantID {
		return nil, apperrors.NewNotFoundError("来源文档不存在")
	}
	if source.ParseStatus != types.ParseStatusCompleted || source.EnableStatus != "enabled" || source.Type == types.KnowledgeTypeFAQ {
		return nil, apperrors.NewBadRequestError("来源须已完成解析且启用")
	}
	if err := access.RejectMovingKnowledge(source); err != nil {
		return nil, err
	}
	_, content, fingerprint, err := wikiSourceMaterial(ctx, s.chunkRepo, kb.TenantID, kb.ID, source.ID)
	if err != nil {
		return nil, err
	}
	if strings.TrimSpace(content) == "" || fingerprint == "" {
		return nil, apperrors.NewBadRequestError("没有可供 Wiki 整理的原文内容")
	}
	atomic, ok := s.taskPendingRepo.(interfaces.WikiBackfillPendingOps)
	if !ok {
		return nil, apperrors.NewServiceUnavailableError("Wiki 补建队列不支持安全去重")
	}
	op, err := newWikiBackfillPendingOp(ctx, kb.TenantID, kb.ID, source.ID)
	if err != nil {
		return nil, err
	}
	summarySlug := "summary/" + slugify(source.ID)
	status, err := atomic.EnqueueWikiBackfillIfAbsent(ctx, op, summarySlug)
	if err != nil {
		return nil, err
	}
	result := &types.WikiBackfillResult{Status: status, KnowledgeID: source.ID, KnowledgeBaseID: kb.ID}
	if status == types.WikiBackfillAlreadyGenerated {
		// Missing/old snapshots are explicitly not a freshness claim. This
		// endpoint only fills missing pages; refreshing existing ones is separate.
		result.NeedsRefresh = true
		if s.wikiRepo != nil {
			page, readErr := s.wikiRepo.GetBySlug(ctx, kb.ID, summarySlug)
			if readErr == nil && page != nil && page.TenantID == kb.TenantID && page.Status == "published" {
				result.NeedsRefresh = types.WikiSourceFingerprints(page.PageMetadata)[source.ID] != source.FileHash+"@"+fingerprint
			}
		}
		return result, nil
	}
	// A duplicate request also re-arms the trigger: a prior network failure may
	// have occurred after DB commit but before the asynq enqueue. Never append
	// another durable op merely to recover a trigger.
	if err := enqueueWikiIngestTrigger(ctx, s.task, kb.TenantID, kb.ID); err != nil {
		result.TriggerRetryPending = true
		logger.Warnf(ctx, "Wiki backfill persisted for source %s; trigger retry pending: %v", source.ID, err)
	}
	return result, nil
}
