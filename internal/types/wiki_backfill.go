package types

const (
	WikiBackfillQueued           = "queued"
	WikiBackfillAlreadyQueued    = "already_queued"
	WikiBackfillAlreadyGenerated = "already_generated"
)

// WikiBackfillResult describes durable scheduling, not model completion.
type WikiBackfillResult struct {
	Status              string `json:"status"`
	KnowledgeID         string `json:"knowledge_id"`
	KnowledgeBaseID     string `json:"knowledge_base_id"`
	TriggerRetryPending bool   `json:"trigger_retry_pending,omitempty"`
	NeedsRefresh        bool   `json:"needs_refresh,omitempty"`
}
