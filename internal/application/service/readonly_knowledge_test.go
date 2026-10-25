package service

import (
	"context"
	"testing"

	"github.com/Tencent/WeKnora/internal/agent/tools"
	"github.com/Tencent/WeKnora/internal/config"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

func TestResearchAssistantRequiresAnExplicitSourceSelection(t *testing.T) {
	a := &types.CustomAgent{ID: types.BuiltinResearchAssistantID, TenantID: 1,
		Config: types.CustomAgentConfig{KBSelectionMode: "all"}}
	a.EnsureDefaults()
	req := &types.QARequest{Session: &types.Session{TenantID: 1}, CustomAgent: a}
	svc := &sessionService{}
	kbs, docs, err := svc.resolveKnowledgeBases(t.Context(), req)
	require.NoError(t, err)
	require.Empty(t, kbs, "opening the assistant must not search every accessible library")
	require.Empty(t, docs)
	req.KnowledgeIDs = []string{"picked-document"}
	kbs, docs, err = svc.resolveKnowledgeBases(t.Context(), req)
	require.NoError(t, err)
	require.Empty(t, kbs, "selecting one document must not expand to its whole library")
	require.Equal(t, req.KnowledgeIDs, docs)
	req.KnowledgeIDs = nil
	req.KnowledgeBaseIDs = []string{"picked-library"}
	kbs, docs, err = svc.resolveKnowledgeBases(t.Context(), req)
	require.NoError(t, err)
	require.Equal(t, req.KnowledgeBaseIDs, kbs)
	require.Empty(t, docs)
}

func TestResearchAssistantRequestCannotBroadenRuntimeCapabilities(t *testing.T) {
	svc := &sessionService{cfg: &config.Config{}, webSearchProviderRepo: &sharedAgentWebSearchRepo{}}
	on := true
	req := &types.QARequest{
		Session: &types.Session{ID: "session", TenantID: 1},
		CustomAgent: &types.CustomAgent{ID: types.BuiltinResearchAssistantID, TenantID: 1, Config: types.CustomAgentConfig{
			AgentMode:        types.AgentModeSmartReasoning,
			AllowedTools:     append(types.ReadOnlyKnowledgeTools(nil), "wiki_write_page", "wiki_flag_issue", "shell_exec", "memory_save"),
			MCPSelectionMode: "all", MCPServices: []string{"external"},
			SkillsSelectionMode: "all", WebSearchEnabled: true, MemoryEnabled: &on,
		}},
		MCPServiceIDs: []string{"external"}, SkillNames: []string{"editor"},
		LocalBrowserEnabled: true, WebSearchEnabled: true,
	}
	cfg, err := svc.buildAgentConfig(t.Context(), req, &types.Tenant{ID: 1}, 1)
	require.NoError(t, err)
	require.True(t, cfg.ReadOnlyKnowledge)
	require.ElementsMatch(t, types.ReadOnlyKnowledgeTools(nil), cfg.AllowedTools)
	require.Empty(t, cfg.WritableKBIDs)
	require.Empty(t, cfg.PinnedMCPServiceIDs)
	require.Empty(t, cfg.PinnedSkillNames)
	require.Equal(t, "none", cfg.MCPSelectionMode)
	require.False(t, cfg.SkillsEnabled)
	require.False(t, cfg.LocalBrowserEnabled)
	require.False(t, cfg.WebSearchEnabled)
	require.False(t, *cfg.MemoryEnabled)
}

// Execute through the real engine registration path and inspect what reaches
// the model, rather than trusting a config-only assertion.
func TestResearchAssistantModelOnlySeesReadOnlyKnowledgeTools(t *testing.T) {
	kb := &types.KnowledgeBase{ID: "kb", TenantID: 7}
	kb.IndexingStrategy.VectorEnabled = true
	kb.IndexingStrategy.WikiEnabled = true
	svc := newToolSurfaceService(kb)
	ctx := context.WithValue(t.Context(), types.TenantIDContextKey, uint64(7))
	cfg := toolSurfaceConfig(append(types.ReadOnlyKnowledgeTools(nil),
		tools.ToolWikiFlagIssue, tools.ToolWikiWritePage, tools.ToolTodoWrite, tools.ToolSearchConversations, "shell_exec")...)
	cfg.ReadOnlyKnowledge = true
	cfg.WritableKBIDs = []string{"kb"}
	cfg.WebSearchEnabled = true
	cfg.LocalBrowserEnabled = true
	cfg.MCPSelectionMode = "all"
	cfg.SkillsEnabled = true
	model := &fakeAgentChatModel{}
	engine, err := svc.CreateAgentEngine(ctx, cfg, model, nil, nil, "session", "message")
	require.NoError(t, err)
	_, err = engine.Execute(ctx, "session", "message", "summarize the selected source", nil)
	require.NoError(t, err)
	require.ElementsMatch(t, types.ReadOnlyKnowledgeTools(nil), model.lastToolNames)

	// Empty/disabled Wiki still leaves original retrieval available.
	kb.IndexingStrategy.WikiEnabled = false
	engine, err = svc.CreateAgentEngine(ctx, cfg, model, nil, nil, "session", "message")
	require.NoError(t, err)
	_, err = engine.Execute(ctx, "session", "message", "find original evidence", nil)
	require.NoError(t, err)
	require.ElementsMatch(t, []string{tools.ToolSearchKnowledge, tools.ToolReadDocument, tools.ToolListDocuments}, model.lastToolNames)
}
