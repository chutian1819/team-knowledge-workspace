package service

import (
	"context"
	"testing"

	"github.com/Tencent/WeKnora/internal/event"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

func TestWritingLibraryFallbackReachesModelWithOriginalRequirements(t *testing.T) {
	model := &captureChatModel{}
	svc := &sessionService{modelService: &stubModelService{chatModel: model}}
	bus := event.NewEventBus()
	cm := &types.ChatManage{
		PipelineRequest: types.PipelineRequest{
			Query:       "请用两句话说明保留修改版本的好处。",
			ChatModelID: "chat-model", FallbackPrompt: "没有检索结果，回答：{{query}}",
		},
		PipelineState: types.PipelineState{
			RewriteQuery:      "保留修改版本的好处",
			WritingRulePrompt: writingRulePrompt([]types.ResearchWritingRuleSnapshot{{ID: "rule", Version: 2, Name: "先结论", Instruction: "先给结论，再解释理由。保留字面量 {{query}}"}}),
		},
		PipelineContext: types.PipelineContext{EventBus: bus.AsEventBusInterface()},
	}
	svc.handleModelFallback(context.Background(), cm)
	require.Len(t, model.lastMessages, 2)
	require.Contains(t, model.lastMessages[0].Content, cm.Query)
	require.Contains(t, model.lastMessages[0].Content, "先给结论，再解释理由。保留字面量 {{query}}")
	require.Equal(t, cm.Query, model.lastMessages[1].Content)
	require.Equal(t, "保留修改版本的好处", cm.RewriteQuery)
}
