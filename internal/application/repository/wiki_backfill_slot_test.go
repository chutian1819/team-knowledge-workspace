package repository

import (
	"context"
	"testing"
	"time"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

func TestWikiDrainStandaloneAndOrdinaryOpsKeepDistinctSlotOwnership(t *testing.T) {
	db, repo, drainer := setupDrainTest(t)
	ctx := context.Background()
	for _, id := range []string{"standalone", "mixed"} {
		insertFinalizingKnowledge(t, db, id, 2)
		op := wikiLane("kb-1", "ingest", id)
		op.Payload = []byte(`{"standalone":true}`)
		require.NoError(t, repo.Enqueue(ctx, op))
	}
	// Same source can acquire ordinary work after a reparse. Only that
	// ordinary work owns a slot; draining the earlier backfill adds none.
	require.NoError(t, repo.Enqueue(ctx, wikiLane("kb-1", "ingest", "mixed")))
	keys, err := drainer.DrainUnclaimedAndRelease(ctx, types.TypeWikiIngest, types.TaskScopeKnowledgeBase, "kb-1", "ingest", time.Now())
	require.NoError(t, err)
	require.Equal(t, []string{"mixed"}, keys)
	var rows []types.Knowledge
	require.NoError(t, db.Order("id").Find(&rows).Error)
	require.Len(t, rows, 2)
	require.Equal(t, "mixed", rows[0].ID)
	require.Equal(t, 1, rows[0].PendingSubtasksCount)
	require.Equal(t, "standalone", rows[1].ID)
	require.Equal(t, 2, rows[1].PendingSubtasksCount)
	require.Equal(t, types.ParseStatusFinalizing, rows[1].ParseStatus)
	count, err := repo.PendingCount(ctx, types.TypeWikiIngest, types.TaskScopeKnowledgeBase, "kb-1")
	require.NoError(t, err)
	require.Zero(t, count)
}
