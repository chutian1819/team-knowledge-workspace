package service

import (
	"context"
	"encoding/json"
	"testing"

	"github.com/Tencent/WeKnora/internal/application/access"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
)

func writingPackageHarness(t *testing.T) (context.Context, context.Context, *ResearchDraftService) {
	t.Helper()
	owner, s := researchWritingHarness(t)
	for _, id := range []uint64{1, 2, 3} {
		require.NoError(t, s.db.Create(&types.Tenant{ID: id, Name: "test", Status: "active"}).Error)
	}
	require.NoError(t, s.db.Create(&types.Organization{ID: "team", Name: "写作团队", OwnerID: "author", OwnerTenantID: 1, InviteCode: "test-team"}).Error)
	for _, id := range []uint64{1, 2} {
		role := types.OrgRoleViewer
		if id == 1 {
			role = types.OrgRoleAdmin
		}
		require.NoError(t, s.db.Create(&types.OrganizationTenantMember{ID: uuid.NewString(), OrganizationID: "team", TenantID: id, Role: role}).Error)
	}
	kbs := s.kb.(researchKBAccessFixture).kbs
	kbs["recipient-private"] = &types.KnowledgeBase{ID: "recipient-private", Name: "接收者私密稿", TenantID: 2, WikiConfig: &types.WikiConfig{ResearchOnly: true}}
	s.kb = writingLibraryKBFixture{researchKBAccessFixture{kbs: kbs}}
	recipient := types.WithExecutionTenant(types.WithCaller(owner, types.Caller{TenantID: 2, UserID: "recipient", Role: types.TenantRoleOwner}), 2)
	return owner, recipient, s
}
func writingPackageRequest(rule *types.ResearchWritingRule) ResearchWritingPackagePublish {
	return ResearchWritingPackagePublish{IdempotencyKey: uuid.NewString(), OrganizationID: "team", Name: "简报方法", Description: "团队通用写作方法", ConfirmNoSource: true, Entries: []ResearchWritingPackageEntry{{SourceRuleID: rule.ID, SourceVersion: rule.Version, Name: "先结论", Instruction: "先给结论，再解释理由。", Reviewed: true}}}
}
func packageRule(t *testing.T, s *ResearchDraftService, id string) types.ResearchWritingRule {
	t.Helper()
	var rule types.ResearchWritingRule
	require.NoError(t, s.db.First(&rule, "package_id = ?", id).Error)
	return rule
}

func TestResearchWritingPackagePrivacyAndIndependentReuse(t *testing.T) {
	owner, recipient, s := writingPackageHarness(t)
	page, proposal := acceptedWritingProposal(t, owner, s)
	source, err := s.CreateWritingRule(owner, "research-kb", ResearchWritingRuleRequest{Name: "秘密客户甲", Instruction: "秘密客户甲要求先说 7812 万元，再解释。", SourceProposalID: proposal.ID})
	require.NoError(t, err)
	source, err = s.DecideWritingRule(owner, "research-kb", source.ID, ResearchWritingRuleDecision{BaseVersion: 1, Status: "active"})
	require.NoError(t, err)
	unselected := activeWritingRule(t, owner, s, "")
	pack, err := s.PublishWritingPackage(owner, writingPackageRequest(source))
	require.NoError(t, err)
	published := packageRule(t, s, pack.ID)
	require.Empty(t, published.KnowledgeBaseID)
	require.Empty(t, published.SourcePageID)
	require.Empty(t, published.SourceProposalID)
	require.Empty(t, published.SourceEventID)
	require.Empty(t, published.Metadata)
	_, err = s.Get(recipient, "research-kb", page.ID)
	require.ErrorIs(t, err, access.ErrForbidden)
	_, err = s.WritingRules(recipient, "research-kb")
	require.ErrorIs(t, err, access.ErrForbidden)
	libraries, err := s.WritingLibraries(recipient)
	require.NoError(t, err)
	raw, err := json.Marshal(libraries)
	require.NoError(t, err)
	for _, private := range []string{"秘密客户甲", "7812", page.ID, proposal.ID, source.ID, unselected.ID, "research-kb", "provenance", "context_event_ids"} {
		require.NotContains(t, string(raw), private)
	}
	require.Contains(t, string(raw), "先给结论，再解释理由。")
	serialized, _ := json.Marshal(pack)
	require.NotContains(t, string(serialized), source.ID)
	require.NotContains(t, string(serialized), "reviewed_by")
	snapshots, err := s.ChatWritingRules(recipient, []string{published.ID}, "")
	require.NoError(t, err)
	require.Equal(t, pack.ID, snapshots[0].PackageID)
	require.Empty(t, snapshots[0].KnowledgeBaseID)
	require.NoError(t, s.ValidateChatWritingRules(recipient, snapshots))
	// Explicit publication survives edits or revocation of the private original.
	_, err = s.DecideWritingRule(owner, "research-kb", source.ID, ResearchWritingRuleDecision{BaseVersion: source.Version, Status: "revoked"})
	require.NoError(t, err)
	require.NoError(t, s.ValidateChatWritingRules(recipient, snapshots))
	draft, err := s.Create(recipient, "recipient-private", ResearchCreateRequest{Title: "个人新任务", TemplateID: "brief"})
	require.NoError(t, err)
	model := &writingChatFixture{researchChatFixture: researchChatFixture{response: &types.ChatResponse{Content: "结论在前。", FinishReason: "stop"}}}
	s.models = researchModelFixture{model: model}
	generated, err := s.Propose(recipient, "recipient-private", draft.ID, ResearchProposeRequest{BaseVersion: draft.Version, ModelID: "native-model", Instruction: "写简报", WritingRuleIDs: []string{published.ID}})
	require.NoError(t, err)
	require.Contains(t, model.messages[0].Content, published.Instruction)
	require.NotContains(t, model.messages[0].Content, "秘密客户甲")
	require.Contains(t, string(generated.WritingRules), pack.ID)
	require.NotContains(t, string(generated.WritingRules), source.ID)
	_, err = s.RevokeWritingPackage(owner, pack.ID, ResearchWritingPackageDecision{BaseVersion: pack.Version})
	require.NoError(t, err)
	_, err = s.ChatWritingRules(recipient, []string{published.ID}, "")
	require.ErrorIs(t, err, ErrResearchConflict)
	require.ErrorIs(t, s.ValidateChatWritingRules(recipient, snapshots), ErrResearchConflict)
	_, err = s.Decide(recipient, "recipient-private", draft.ID, generated.ID, true)
	require.ErrorIs(t, err, ErrResearchConflict)
	libraries, err = s.WritingLibraries(recipient)
	require.NoError(t, err)
	for _, library := range libraries {
		require.NotEqual(t, pack.ID, library.PackageID)
	}
}

func TestResearchWritingPackageReviewValidationAndOwnership(t *testing.T) {
	owner, recipient, s := writingPackageHarness(t)
	source := activeWritingRule(t, owner, s, "")
	tests := []struct {
		name string
		edit func(*ResearchWritingPackagePublish)
	}{
		{"unreviewed", func(r *ResearchWritingPackagePublish) { r.Entries[0].Reviewed = false }},
		{"unconfirmed_scope", func(r *ResearchWritingPackagePublish) { r.ConfirmNoSource = false }},
		{"duplicate", func(r *ResearchWritingPackagePublish) { r.Entries = append(r.Entries, r.Entries[0]) }},
		{"empty", func(r *ResearchWritingPackagePublish) { r.Entries = nil }},
		{"invalid_key", func(r *ResearchWritingPackagePublish) { r.IdempotencyKey = "bad" }},
		{"noncanonical_key", func(r *ResearchWritingPackagePublish) { r.IdempotencyKey = "urn:uuid:" + r.IdempotencyKey }},
		{"blank_public_body", func(r *ResearchWritingPackagePublish) { r.Entries[0].Instruction = " " }},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			req := writingPackageRequest(source)
			tt.edit(&req)
			_, err := s.PublishWritingPackage(owner, req)
			require.ErrorIs(t, err, ErrResearchInput)
		})
	}
	req := writingPackageRequest(source)
	req.Entries[0].SourceVersion++
	_, err := s.PublishWritingPackage(owner, req)
	require.ErrorIs(t, err, ErrResearchConflict)
	for _, role := range []types.TenantRole{types.TenantRoleViewer, types.TenantRoleContributor} {
		caller := types.WithCaller(owner, types.Caller{TenantID: 1, UserID: "limited", Role: role})
		_, err := s.PublishWritingPackage(caller, writingPackageRequest(source))
		require.ErrorIs(t, err, access.ErrForbidden)
	}
	require.NoError(t, s.db.Model(&types.OrganizationTenantMember{}).Where("tenant_id = 2").Update("role", types.OrgRoleEditor).Error)
	_, err = s.PublishWritingPackage(recipient, writingPackageRequest(source))
	require.ErrorIs(t, err, access.ErrForbidden)
	candidate, err := s.CreateWritingRule(owner, "research-kb", ResearchWritingRuleRequest{Name: "未审核", Instruction: "用短句"})
	require.NoError(t, err)
	_, err = s.PublishWritingPackage(owner, writingPackageRequest(candidate))
	require.ErrorIs(t, err, ErrResearchConflict)
	pack, err := s.PublishWritingPackage(owner, writingPackageRequest(source))
	require.NoError(t, err)
	published := packageRule(t, s, pack.ID)
	_, err = s.PublishWritingPackage(owner, writingPackageRequest(&published))
	require.ErrorIs(t, err, access.ErrForbidden)
	_, err = s.RevokeWritingPackage(recipient, pack.ID, ResearchWritingPackageDecision{BaseVersion: 1})
	require.ErrorIs(t, err, access.ErrNotFound)
	require.NoError(t, s.db.Model(&types.OrganizationTenantMember{}).Where("tenant_id = 1").Update("role", types.OrgRoleViewer).Error)
	_, err = s.PublishWritingPackage(owner, writingPackageRequest(source))
	require.ErrorIs(t, err, access.ErrForbidden)
}

func TestResearchWritingPackageMembershipAndAudience(t *testing.T) {
	for _, scenario := range []string{"recipient_left", "publisher_left", "workspace_disabled", "team_deleted", "outside_team_target"} {
		t.Run(scenario, func(t *testing.T) {
			owner, recipient, s := writingPackageHarness(t)
			source := activeWritingRule(t, owner, s, "")
			pack, err := s.PublishWritingPackage(owner, writingPackageRequest(source))
			require.NoError(t, err)
			rule := packageRule(t, s, pack.ID)
			snapshots, err := s.ChatWritingRules(recipient, []string{rule.ID}, "")
			require.NoError(t, err)
			switch scenario {
			case "recipient_left":
				require.NoError(t, s.db.Where("organization_id = ? AND tenant_id = ?", "team", 2).Delete(&types.OrganizationTenantMember{}).Error)
			case "publisher_left":
				require.NoError(t, s.db.Where("organization_id = ? AND tenant_id = ?", "team", 1).Delete(&types.OrganizationTenantMember{}).Error)
			case "workspace_disabled":
				require.NoError(t, s.db.Model(&types.Tenant{}).Where("id = 1").Update("status", "disabled").Error)
			case "team_deleted":
				require.NoError(t, s.db.Delete(&types.Organization{}, "id = ?", "team").Error)
			case "outside_team_target":
				s.shares = researchShareAccessFixture{visible: map[string]map[uint64]bool{"recipient-private": {3: true}}}
				_, err := s.loadWritingRules(recipient, "recipient-private", &types.WikiPage{}, []string{rule.ID})
				require.ErrorIs(t, err, access.ErrForbidden)
				require.NoError(t, s.ValidateChatWritingRules(recipient, snapshots))
				return
			}
			require.ErrorIs(t, s.ValidateChatWritingRules(recipient, snapshots), access.ErrForbidden)
			_, err = s.ChatWritingRules(recipient, []string{rule.ID}, "")
			require.ErrorIs(t, err, access.ErrForbidden)
			libraries, err := s.WritingLibraries(recipient)
			require.NoError(t, err)
			for _, library := range libraries {
				require.NotEqual(t, pack.ID, library.PackageID)
			}
		})
	}
}

func TestResearchWritingPackageIdempotencyAndSnapshotForgery(t *testing.T) {
	owner, recipient, s := writingPackageHarness(t)
	source := activeWritingRule(t, owner, s, "brief")
	req := writingPackageRequest(source)
	pack, err := s.PublishWritingPackage(owner, req)
	require.NoError(t, err)
	replay, err := s.PublishWritingPackage(owner, req)
	require.NoError(t, err)
	require.Equal(t, pack.ID, replay.ID)
	var count int64
	require.NoError(t, s.db.Model(&types.ResearchWritingRule{}).Where("package_id = ?", pack.ID).Count(&count).Error)
	require.EqualValues(t, 1, count)
	req.Name = "changed"
	_, err = s.PublishWritingPackage(owner, req)
	require.ErrorIs(t, err, ErrResearchConflict)
	rule := packageRule(t, s, pack.ID)
	_, err = s.ChatWritingRules(recipient, []string{rule.ID}, "")
	require.ErrorIs(t, err, ErrResearchInput)
	snapshots, err := s.ChatWritingRules(recipient, []string{rule.ID}, "brief")
	require.NoError(t, err)
	forged := append([]types.ResearchWritingRuleSnapshot{}, snapshots...)
	forged[0].KnowledgeBaseID = "research-kb"
	require.Error(t, s.ValidateChatWritingRules(recipient, forged))
	forged = append([]types.ResearchWritingRuleSnapshot{}, snapshots...)
	forged[0].Instruction = "forged"
	require.ErrorIs(t, s.ValidateChatWritingRules(recipient, forged), ErrResearchConflict)
	_, err = s.RevokeWritingPackage(owner, pack.ID, ResearchWritingPackageDecision{BaseVersion: 99})
	require.ErrorIs(t, err, ErrResearchConflict)
	require.NoError(t, s.ValidateChatWritingRules(recipient, snapshots))
}
