package handler

import "github.com/Tencent/WeKnora/internal/types"

// Expose only the reviewed writing snapshot alongside a history message. The
// internal execution context remains private (agent scope, trace context, etc.).
type writingMessageView struct {
	*types.Message
	WritingRules []types.ResearchWritingRuleSnapshot `json:"writing_rules,omitempty"`
}

func writingMessageViews(messages []*types.Message) []writingMessageView {
	if messages == nil {
		return nil
	}
	result := make([]writingMessageView, 0, len(messages))
	for _, message := range messages {
		if message == nil {
			continue
		}
		result = append(result, writingMessageView{Message: message, WritingRules: message.ExecutionContext.WritingRules})
	}
	return result
}
