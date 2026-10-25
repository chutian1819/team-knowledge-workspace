package handler

import (
	"encoding/json"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"testing"
)

func TestWritingLibraryMessageHistoryExposesOnlySelection(t *testing.T) {
	message := &types.Message{ID: "answer", Content: "正文", ExecutionContext: types.MessageExecutionContext{AgentConfigHash: "private-agent-hash", LangfuseTraceparent: "private-trace", WritingRules: []types.ResearchWritingRuleSnapshot{{ID: "rule", KnowledgeBaseID: "library", Name: "结构", Instruction: "先写结论", Version: 2}}}}
	raw, err := json.Marshal(writingMessageViews([]*types.Message{message}))
	require.NoError(t, err)
	require.Contains(t, string(raw), `"content":"正文"`)
	require.Contains(t, string(raw), `"writing_rules"`)
	require.Contains(t, string(raw), `"version":2`)
	require.NotContains(t, string(raw), "execution_context")
	require.NotContains(t, string(raw), "private-agent-hash")
	require.NotContains(t, string(raw), "private-trace")
	require.Nil(t, writingMessageViews(nil))
}
