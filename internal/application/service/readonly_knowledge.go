package service

import "github.com/Tencent/WeKnora/internal/types"

func restrictReadOnlyKnowledgeConfig(config *types.AgentConfig) {
	if config == nil || !config.ReadOnlyKnowledge {
		return
	}
	config.AllowedTools = types.ReadOnlyKnowledgeTools(config.AllowedTools)
	config.WritableKBIDs = nil
	config.LocalBrowserEnabled = false
	config.WebSearchEnabled = false
	config.MCPSelectionMode = "none"
	config.MCPServices = nil
	config.PinnedMCPServiceIDs = nil
	config.SkillsEnabled = false
	config.AllowedSkills = nil
	config.PinnedSkillNames = nil
	config.TenantSkills = nil
	config.SkillDirs = nil
	config.SandboxConfigID = ""
	config.AttachmentSandboxCopies = nil
	disabled := false
	config.MemoryEnabled = &disabled
}
