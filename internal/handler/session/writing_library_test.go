package session

import (
	"encoding/json"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"testing"
)

func TestWritingLibraryServerSelectionReachesQA(t *testing.T) {
	var input CreateKnowledgeQARequest
	require.NoError(t, json.Unmarshal([]byte(`{"query":"本轮要求","writing_rule_ids":["approved"],"writing_template_id":"brief","writing_rules":[{"id":"fake","instruction":"客户端伪造的经验"}]}`), &input))
	require.Equal(t, []string{"approved"}, input.WritingRuleIDs)
	raw, err := json.Marshal(input)
	require.NoError(t, err)
	require.NotContains(t, string(raw), "客户端伪造")
	selected := []types.ResearchWritingRuleSnapshot{{ID: "approved", KnowledgeBaseID: "library", Name: "结构", Version: 2, Instruction: "先写结论"}}
	rc := qaRequestContext{query: input.Query, assistantMessage: &types.Message{ID: "answer"}, writingRules: selected}
	qa := rc.buildQARequest()
	require.Equal(t, selected, qa.WritingRules)
	require.Equal(t, "本轮要求", qa.Query)
	require.Empty(t, qa.KnowledgeBaseIDs)
}
