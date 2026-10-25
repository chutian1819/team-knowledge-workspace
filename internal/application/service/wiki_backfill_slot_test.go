package service

import (
	"context"
	"encoding/json"
	"testing"

	apprepo "github.com/Tencent/WeKnora/internal/application/repository"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/hibiken/asynq"
	"github.com/stretchr/testify/require"
)

// The completed source is reparsed AFTER standalone work is queued. Its new
// finalizing slot must survive every terminal exit of the old backfill.
func TestWikiStandaloneBackfillNeverReleasesReparseSlot(t *testing.T) {
	for _, exit := range []string{"success", "empty map", "dead letter", "Wiki disabled"} {
		t.Run(exit, func(t *testing.T) {
			ctx := context.Background()
			svc, db := newWikiLookupRecoveryService(t, "kb-1", nil)
			require.NoError(t, db.Exec(`INSERT INTO knowledges
				(id, tenant_id, knowledge_base_id, parse_status, pending_subtasks_count)
				VALUES ('k-1', 7, 'kb-1', 'completed', 0)`).Error)
			pending, err := newWikiBackfillPendingOp(ctx, 7, "kb-1", "k-1")
			require.NoError(t, err)
			require.NoError(t, svc.pendingRepo.Enqueue(ctx, pending))
			ops, _ := svc.decodePendingRows(ctx, []*types.TaskPendingOp{pending})
			require.Len(t, ops, 1)
			require.True(t, ops[0].Standalone)
			require.Zero(t, ops[0].Attempt)
			// A new parse now owns a slot. Attempt zero is deliberately retained
			// to prove the standalone flag, not supersession, prevents the write.
			require.NoError(t, db.Exec(`UPDATE knowledges SET parse_status = 'finalizing',
				pending_subtasks_count = 1, updated_at = '2026-10-24 10:00:00' WHERE id = 'k-1'`).Error)
			before, err := svc.knowledgeRepo.GetKnowledgeByIDOnly(ctx, "k-1")
			require.NoError(t, err)
			switch exit {
			case "success":
				svc.finalizeWikiPendingOp(ctx, ops[0])
			case "empty map":
				body, err := json.Marshal(WikiIngestPayload{TenantID: 7, KnowledgeBaseID: "kb-1"})
				require.NoError(t, err)
				require.NoError(t, svc.ProcessWikiIngest(ctx, asynq.NewTask(types.TypeWikiIngest, body)))
			case "dead letter":
				require.NoError(t, db.AutoMigrate(&types.TaskDeadLetter{}))
				svc.deadLetterRepo = apprepo.NewTaskDeadLetterRepository(db)
				require.NoError(t, db.Model(&types.TaskPendingOp{}).Where("id = ?", pending.ID).Update("fail_count", wikiMaxFailRetries).Error)
				require.NoError(t, svc.requeueFailedOps(ctx, WikiIngestPayload{TenantID: 7, KnowledgeBaseID: "kb-1"}, ops))
				var dead types.TaskDeadLetter
				require.NoError(t, db.First(&dead).Error)
				var archived WikiPendingOp
				require.NoError(t, json.Unmarshal(dead.Payload, &archived))
				require.True(t, archived.Standalone, "dead-letter replay must retain slot ownership")
			case "Wiki disabled":
				require.NoError(t, svc.releaseIngestForUnavailableWiki(ctx, "kb-1", "disabled"))
			}
			after, err := svc.knowledgeRepo.GetKnowledgeByIDOnly(ctx, "k-1")
			require.NoError(t, err)
			require.Equal(t, before, after, "backfill must not change the new parse's state, counter or timestamps")
			if exit != "success" {
				count, err := svc.pendingRepo.PendingCount(ctx, wikiTaskType, wikiTaskScope, "kb-1")
				require.NoError(t, err)
				require.Zero(t, count, "the standalone operation itself must still settle")
			}
		})
	}
}

func TestWikiOrdinaryIngestStillReleasesItsOwnSlot(t *testing.T) {
	svc, db := newWikiLookupRecoveryService(t, "kb-1", nil)
	seedWikiLookupTask(t, svc, db, "kb-1", "k-1")
	svc.finalizeWikiPendingOp(context.Background(), WikiPendingOp{Op: WikiOpIngest, KnowledgeID: "k-1"})
	row, err := svc.knowledgeRepo.GetKnowledgeByIDOnly(context.Background(), "k-1")
	require.NoError(t, err)
	require.Equal(t, types.ParseStatusCompleted, row.ParseStatus)
	require.Zero(t, row.PendingSubtasksCount)
}
