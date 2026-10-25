package interfaces

import (
	"context"

	"github.com/Tencent/WeKnora/internal/types"
)

// WikiIngestBackfiller is deliberately optional so unrelated KnowledgeService
// implementations do not gain a model-backed maintenance requirement.
type WikiIngestBackfiller interface {
	BackfillWikiIngest(ctx context.Context, kbID, knowledgeID string) (*types.WikiBackfillResult, error)
}

// WikiBackfillPendingOps atomically checks the live source, existing generated
// summary and all pending operations (including claimed rows) before inserting.
// Implementations must serialize with other backfills and ordinary KB enqueues.
type WikiBackfillPendingOps interface {
	EnqueueWikiBackfillIfAbsent(ctx context.Context, op *types.TaskPendingOp, summarySlug string) (string, error)
}
