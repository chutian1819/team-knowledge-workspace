package service

import (
	"context"
	"encoding/json"
	"github.com/Tencent/WeKnora/internal/application/access"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"testing"
)

func TestResearchWritingLibraryCrossDraftAndRevocation(t *testing.T) {
	ctx, s := researchWritingHarness(t)
	require.NoError(t, s.db.AutoMigrate(&types.Tenant{}))
	kbs := s.kb.(researchKBAccessFixture).kbs
	kbs["other-library"] = &types.KnowledgeBase{ID: "other-library", TenantID: 1, WikiConfig: &types.WikiConfig{ResearchOnly: true}}
	rule := activeWritingRule(t, ctx, s, "brief")
	page, err := s.Create(ctx, "other-library", ResearchCreateRequest{Title: "跨任务写作", TemplateID: "brief"})
	require.NoError(t, err)
	model := &writingChatFixture{researchChatFixture: researchChatFixture{response: &types.ChatResponse{Content: "先给结论。", FinishReason: "stop"}}}
	s.models = researchModelFixture{model: model}
	proposal, err := s.Propose(ctx, "other-library", page.ID, ResearchProposeRequest{BaseVersion: 1, Instruction: "给出短结论", ModelID: "native-model", WritingRuleIDs: []string{rule.ID}})
	require.NoError(t, err)
	require.Contains(t, model.messages[0].Content, rule.Instruction)
	var snapshots []types.ResearchWritingRuleSnapshot
	require.NoError(t, json.Unmarshal(proposal.WritingRules, &snapshots))
	require.Equal(t, "research-kb", snapshots[0].KnowledgeBaseID)
	require.NoError(t, s.ValidateChatWritingRules(ctx, snapshots))
	_, err = s.DecideWritingRule(ctx, "research-kb", rule.ID, ResearchWritingRuleDecision{BaseVersion: rule.Version, Status: "revoked"})
	require.NoError(t, err)
	require.ErrorIs(t, s.ValidateChatWritingRules(ctx, snapshots), ErrResearchConflict)
	_, err = s.Decide(ctx, "other-library", page.ID, proposal.ID, true)
	require.ErrorIs(t, err, ErrResearchConflict)
}

func TestResearchWritingLibraryChatScopeAndSharing(t *testing.T) {
	ctx, s := researchWritingHarness(t)
	general := activeWritingRule(t, ctx, s, "")
	scoped := activeWritingRule(t, ctx, s, "brief")
	foreign := types.WithCaller(ctx, types.Caller{TenantID: 2, UserID: "colleague", Role: types.TenantRoleOwner})
	_, err := s.ChatWritingRules(foreign, []string{general.ID}, "")
	require.ErrorIs(t, err, access.ErrForbidden)
	shares := researchShareAccessFixture{visible: map[string]map[uint64]bool{"research-kb": {2: true}}}
	s.shares = shares
	loaded, err := s.ChatWritingRules(foreign, []string{general.ID, scoped.ID}, "brief")
	require.NoError(t, err)
	require.Len(t, loaded, 2)
	require.Equal(t, "research-kb", loaded[0].KnowledgeBaseID)
	_, err = s.ChatWritingRules(foreign, []string{scoped.ID}, "")
	require.ErrorIs(t, err, ErrResearchInput)
	_, err = s.ChatWritingRules(ctx, []string{general.ID, general.ID}, "")
	require.ErrorIs(t, err, ErrResearchInput)
	_, err = s.ChatWritingRules(ctx, []string{"1", "2", "3", "4", "5", "6"}, "")
	require.ErrorIs(t, err, ErrResearchInput)
	candidate, err := s.CreateWritingRule(ctx, "research-kb", ResearchWritingRuleRequest{Name: "候选", Instruction: "简洁"})
	require.NoError(t, err)
	_, err = s.ChatWritingRules(ctx, []string{candidate.ID}, "")
	require.ErrorIs(t, err, ErrResearchInput)
	shares.visible["research-kb"][2] = false
	require.ErrorIs(t, s.ValidateChatWritingRules(foreign, loaded), access.ErrForbidden)
	none, err := s.ChatWritingRules(foreign, nil, "")
	require.NoError(t, err)
	require.Empty(t, none)
	require.Empty(t, WritingRulesPrompt(none))
}

func TestResearchWritingLibraryDoesNotWidenAudience(t *testing.T) {
	ctx, s := researchWritingHarness(t)
	require.NoError(t, s.db.AutoMigrate(&types.Tenant{}))
	s.kb.(researchKBAccessFixture).kbs["team"] = &types.KnowledgeBase{ID: "team", TenantID: 2, WikiConfig: &types.WikiConfig{ResearchOnly: true}}
	s.shares = researchShareAccessFixture{visible: map[string]map[uint64]bool{"team": {1: true}}}
	rule := activeWritingRule(t, ctx, s, "")
	_, err := s.loadWritingRules(ctx, "team", &types.WikiPage{}, []string{rule.ID})
	require.ErrorIs(t, err, access.ErrForbidden)
	snapshots, err := s.ChatWritingRules(ctx, []string{rule.ID}, "")
	require.NoError(t, err)
	snapshots[0].KnowledgeBaseID = "team"
	require.Error(t, s.ValidateChatWritingRules(ctx, snapshots), "snapshot must not forge its source library")
}

type writingLibraryKBFixture struct{ researchKBAccessFixture }

func (f writingLibraryKBFixture) ListKnowledgeBases(context.Context) ([]*types.KnowledgeBase, error) {
	result := []*types.KnowledgeBase{}
	for _, kb := range f.kbs {
		result = append(result, kb)
	}
	return result, nil
}
func TestResearchWritingLibraryCatalogueFiltersInaccessibleLibraries(t *testing.T) {
	ctx, s := researchWritingHarness(t)
	rule := activeWritingRule(t, ctx, s, "")
	kbs := s.kb.(researchKBAccessFixture).kbs
	kbs["private-foreign"] = &types.KnowledgeBase{ID: "private-foreign", Name: "secret", TenantID: 2, WikiConfig: &types.WikiConfig{ResearchOnly: true}}
	kbs["documents"] = &types.KnowledgeBase{ID: "documents", TenantID: 1}
	s.kb = writingLibraryKBFixture{researchKBAccessFixture{kbs: kbs}}
	libraries, err := s.WritingLibraries(ctx)
	require.NoError(t, err)
	require.Len(t, libraries, 1)
	require.True(t, libraries[0].CanEdit)
	require.Equal(t, rule.ID, libraries[0].Rules[0].ID)
	legacy := types.ResearchProposal{}
	legacy.WritingRules, _ = json.Marshal([]types.ResearchWritingRuleSnapshot{{ID: rule.ID, Version: rule.Version, Name: rule.Name, Instruction: rule.Instruction}})
	require.NoError(t, s.validateProposalWritingSources(ctx, "research-kb", &legacy))
}
