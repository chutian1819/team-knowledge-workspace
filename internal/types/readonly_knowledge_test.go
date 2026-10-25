package types

import (
	"testing"

	"github.com/stretchr/testify/require"
)

func TestResearchAssistantSavedOverridesCannotEnableWrites(t *testing.T) {
	on := true
	a := &CustomAgent{ID: BuiltinResearchAssistantID, Config: CustomAgentConfig{
		AgentMode:        AgentModeQuickAnswer,
		AllowedTools:     []string{"wiki_write_page", "wiki_search", "wiki_flag_issue", "shell_exec", "wiki_search", "search_knowledge"},
		MCPSelectionMode: "all", MCPServices: []string{"external"},
		SkillsSelectionMode: "all", SelectedSkills: []string{"editor"},
		SandboxConfigID: "workspace", WebSearchEnabled: true, MemoryEnabled: &on,
	}}
	a.EnsureDefaults()
	require.Equal(t, AgentModeSmartReasoning, a.Config.AgentMode)
	require.Equal(t, []string{"wiki_search", "search_knowledge"}, a.Config.AllowedTools)
	require.Equal(t, "none", a.Config.MCPSelectionMode)
	require.Empty(t, a.Config.MCPServices)
	require.Equal(t, "none", a.Config.SkillsSelectionMode)
	require.Empty(t, a.Config.SelectedSkills)
	require.Empty(t, a.Config.SandboxConfigID)
	require.False(t, a.Config.WebSearchEnabled)
	require.False(t, *a.Config.MemoryEnabled)
	require.True(t, *a.Config.CitationEnabled)
	value, err := a.Config.Value()
	require.NoError(t, err)
	var restored CustomAgentConfig
	require.NoError(t, restored.Scan(value))
	require.Equal(t, a.Config.AllowedTools, restored.AllowedTools)

	a.Config.AllowedTools = []string{}
	a.EnsureDefaults()
	require.NotNil(t, a.Config.AllowedTools)
	require.Empty(t, a.Config.AllowedTools, "an explicit empty allowlist must never regain tools")
	custom := &CustomAgent{ID: "my-editor", Config: CustomAgentConfig{AllowedTools: []string{"wiki_write_page"}}}
	custom.EnsureDefaults()
	require.Equal(t, []string{"wiki_write_page"}, custom.Config.AllowedTools, "other agents retain their own capabilities")
}
