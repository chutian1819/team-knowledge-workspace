package service

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/Tencent/WeKnora/internal/application/access"
	"github.com/Tencent/WeKnora/internal/types"
)

// Reusing guidance must not publish private instructions into a wider audience.
// Personal chat has no destination KB; its session already has an owner scope.
func (s *ResearchDraftService) validateWritingLibraryAudience(ctx context.Context, targetID, sourceID string) error {
	if targetID == "" || targetID == sourceID {
		return nil
	}
	target, err := s.kb.GetKnowledgeBaseByIDOnly(ctx, targetID)
	if err != nil {
		return err
	}
	source, err := s.kb.GetKnowledgeBaseByIDOnly(ctx, sourceID)
	if err != nil {
		return err
	}
	var tenants []uint64
	if err = s.db.WithContext(ctx).Model(&types.Tenant{}).Where("status = ?", "active").Pluck("id", &tenants).Error; err != nil {
		return err
	}
	tenants = append(tenants, target.TenantID)
	for _, tenant := range tenants {
		visible, err := researchAudienceCanRead(ctx, target, tenant, s.shares, s.agents)
		if err != nil {
			return err
		}
		if !visible {
			continue
		}
		allowed, err := researchAudienceCanRead(ctx, source, tenant, s.shares, s.agents)
		if err != nil {
			return err
		}
		if !allowed {
			return fmt.Errorf("%w: 研究稿的可见范围大于所选经验库，请先统一共享范围或使用私密研究稿", access.ErrForbidden)
		}
	}
	return nil
}

// A library keeps the existing KB audience and provenance. Reuse references the
// original rule; it never creates a detached copy that survives revocation.
type ResearchWritingLibrary struct {
	KnowledgeBaseID  string                       `json:"knowledge_base_id"`
	PackageID        string                       `json:"package_id,omitempty"`
	Description      string                       `json:"description,omitempty"`
	OrganizationID   string                       `json:"organization_id,omitempty"`
	OrganizationName string                       `json:"organization_name,omitempty"`
	PackageVersion   int                          `json:"package_version,omitempty"`
	PackageStatus    string                       `json:"package_status,omitempty"`
	CanManage        bool                         `json:"can_manage,omitempty"`
	Available        bool                         `json:"available"`
	Name             string                       `json:"name"`
	Shared           bool                         `json:"shared"`
	CanEdit          bool                         `json:"can_edit"`
	Rules            []*types.ResearchWritingRule `json:"rules"`
}

func writingSnapshotKB(snapshot types.ResearchWritingRuleSnapshot, fallback string) string {
	if snapshot.PackageID != "" {
		return ""
	}
	if snapshot.KnowledgeBaseID != "" {
		return snapshot.KnowledgeBaseID
	}
	return fallback // Historical same-KB snapshots remain readable.
}

func (s *ResearchDraftService) WritingLibraries(ctx context.Context) ([]ResearchWritingLibrary, error) {
	bases, err := s.kb.ListKnowledgeBases(ctx)
	if err != nil {
		return nil, err
	}
	caller := types.CallerFromContext(ctx).Normalize()
	if s.shares != nil {
		shared, err := s.shares.ListSharedKnowledgeBases(ctx, caller.TenantID, caller.Role)
		if err != nil {
			return nil, err
		}
		for _, item := range shared {
			if item != nil {
				bases = append(bases, item.KnowledgeBase)
			}
		}
	}
	result := []ResearchWritingLibrary{}
	seen := map[string]bool{}
	for _, kb := range bases {
		if kb == nil || seen[kb.ID] || kb.WikiConfig == nil || !kb.WikiConfig.ResearchOnly {
			continue
		}
		seen[kb.ID] = true
		rules, err := s.WritingRules(ctx, kb.ID)
		if errors.Is(err, access.ErrForbidden) || errors.Is(err, access.ErrNotFound) {
			continue
		}
		if err != nil {
			return nil, err
		}
		_, _, editErr := s.authorize(ctx, kb.ID, true)
		result = append(result, ResearchWritingLibrary{KnowledgeBaseID: kb.ID, Name: kb.Name, Shared: kb.TenantID != caller.TenantID, CanEdit: editErr == nil, Rules: rules})
	}
	packages, err := s.writingPackageLibraries(ctx)
	if err != nil {
		return nil, err
	}
	return append(result, packages...), nil
}

// Chat selects a document type explicitly, just as a research draft does.
// An empty type permits only general rules; it does not widen applicability.
func (s *ResearchDraftService) ChatWritingRules(ctx context.Context, ids []string, templateID string) ([]types.ResearchWritingRuleSnapshot, error) {
	if len(ids) == 0 {
		return nil, nil
	}
	if err := validateWritingRule("scope", "scope", templateID); err != nil {
		return nil, err
	}
	metadata, _ := json.Marshal(map[string]string{"template_id": templateID})
	return s.loadWritingRules(ctx, "", &types.WikiPage{PageMetadata: metadata}, ids)
}

// Reauthorize after slow attachment processing. A selection snapshot is an
// audit record, not a grant that can bypass a later revocation.
func (s *ResearchDraftService) ValidateChatWritingRules(ctx context.Context, snapshots []types.ResearchWritingRuleSnapshot) error {
	if len(snapshots) == 0 {
		return nil
	}
	raw, _ := json.Marshal(snapshots)
	if err := s.validateProposalWritingSources(ctx, "", &types.ResearchProposal{WritingRules: raw}); err != nil {
		return err
	}
	return checkWritingSnapshotRows(s.db.WithContext(ctx), "", snapshots)
}

// WritingRulesPrompt is shared by draft, quick-answer and agent paths.
func WritingRulesPrompt(snapshots []types.ResearchWritingRuleSnapshot) string {
	return writingRulePrompt(snapshots)
}
