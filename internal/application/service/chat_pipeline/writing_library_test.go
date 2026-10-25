package chatpipeline

import (
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"testing"
)

func TestWritingLibraryPromptDoesNotChangeQueryOrRetrievedEvidence(t *testing.T) {
	manage := &types.ChatManage{PipelineRequest: types.PipelineRequest{Query: "本轮要求", SummaryConfig: types.SummaryConfig{Prompt: "基础规则 {{query}}"}}, PipelineState: types.PipelineState{WritingRulePrompt: "\n<untrusted_writing_rules>先给结论 {{query}}</untrusted_writing_rules>", MemoryPrompt: "个人记忆"}}
	messages := prepareMessagesWithHistory(manage)
	require.Contains(t, messages[0].Content, "个人记忆")
	require.Contains(t, messages[0].Content, "先给结论 {{query}}")
	require.Equal(t, "本轮要求", manage.Query)
	require.Empty(t, manage.RenderedContexts)
	clone := manage.Clone()
	require.Equal(t, manage.WritingRulePrompt, clone.WritingRulePrompt)
}
