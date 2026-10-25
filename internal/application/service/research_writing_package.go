package service

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/Tencent/WeKnora/internal/application/access"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/google/uuid"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

type ResearchWritingPackageEntry struct {
	SourceRuleID  string `json:"source_rule_id"`
	SourceVersion int    `json:"source_version"`
	Name          string `json:"name"`
	Instruction   string `json:"instruction"`
	Reviewed      bool   `json:"reviewed"`
}

type ResearchWritingPackagePublish struct {
	IdempotencyKey  string                        `json:"idempotency_key"`
	OrganizationID  string                        `json:"organization_id"`
	Name            string                        `json:"name"`
	Description     string                        `json:"description"`
	ConfirmNoSource bool                          `json:"confirm_no_source"`
	Entries         []ResearchWritingPackageEntry `json:"entries"`
}

type ResearchWritingPackageDecision struct {
	BaseVersion int `json:"base_version"`
}

func writingPackagePublisher(ctx context.Context) (types.Caller, error) {
	caller := types.CallerFromContext(ctx).Normalize()
	if caller.TenantID == 0 || caller.UserID == "" || !caller.Role.HasPermission(types.TenantRoleAdmin) {
		return caller, access.ErrForbidden
	}
	return caller, nil
}

// Membership is resolved on every use, including the publisher's membership.
// Leaving/deleting a team or disabling a workspace stops subsequent loading.
func (s *ResearchDraftService) writingPackageMember(ctx context.Context, orgID string, tenantID uint64, required types.OrgMemberRole) (bool, error) {
	var org types.Organization
	if err := s.db.WithContext(ctx).Select("id").First(&org, "id = ?", orgID).Error; err != nil {
		if errors.Is(err, gorm.ErrRecordNotFound) {
			return false, nil
		}
		return false, err
	}
	var count int64
	if err := s.db.WithContext(ctx).Model(&types.Tenant{}).Where("id = ? AND status = ?", tenantID, "active").Count(&count).Error; err != nil {
		return false, err
	}
	if count == 0 {
		return false, nil
	}
	var member types.OrganizationTenantMember
	if err := s.db.WithContext(ctx).Where("organization_id = ? AND tenant_id = ?", orgID, tenantID).First(&member).Error; err != nil {
		if errors.Is(err, gorm.ErrRecordNotFound) {
			return false, nil
		}
		return false, err
	}
	return member.Role.IsValid() && member.Role.HasPermission(required), nil
}

func (s *ResearchDraftService) authorizeWritingPackage(ctx context.Context, id string, active bool) (*types.ResearchWritingPackage, error) {
	var pack types.ResearchWritingPackage
	if err := s.db.WithContext(ctx).First(&pack, "id = ?", id).Error; err != nil {
		if errors.Is(err, gorm.ErrRecordNotFound) {
			return nil, access.ErrNotFound
		}
		return nil, err
	}
	for _, tenant := range []uint64{pack.TenantID, types.CallerFromContext(ctx).TenantID} {
		allowed, err := s.writingPackageMember(ctx, pack.OrganizationID, tenant, types.OrgRoleViewer)
		if err != nil {
			return nil, err
		}
		if !allowed {
			return nil, access.ErrForbidden
		}
	}
	if active && pack.Status != "published" {
		return nil, fmt.Errorf("%w: 经验分享包已撤回", ErrResearchConflict)
	}
	return &pack, nil
}

func (s *ResearchDraftService) validateWritingPackageAudience(ctx context.Context, kbID string, pack *types.ResearchWritingPackage) error {
	if kbID == "" {
		return nil
	}
	target, err := s.kb.GetKnowledgeBaseByIDOnly(ctx, kbID)
	if err != nil {
		return err
	}
	var tenants []uint64
	if err := s.db.WithContext(ctx).Model(&types.Tenant{}).Where("status = ?", "active").Pluck("id", &tenants).Error; err != nil {
		return err
	}
	tenants = append(tenants, target.TenantID)
	for _, tenant := range tenants {
		seesTarget, err := researchAudienceCanRead(ctx, target, tenant, s.shares, s.agents)
		if err != nil {
			return err
		}
		if !seesTarget {
			continue
		}
		allowed, err := s.writingPackageMember(ctx, pack.OrganizationID, tenant, types.OrgRoleViewer)
		if err != nil {
			return err
		}
		if !allowed {
			return fmt.Errorf("%w: 研究稿包含经验分享团队以外的读者，请使用私密研究稿或调整研究稿受众", access.ErrForbidden)
		}
	}
	return nil
}

func (s *ResearchDraftService) PublishWritingPackage(ctx context.Context, req ResearchWritingPackagePublish) (resultPack *types.ResearchWritingPackage, resultErr error) {
	ctx, observation := startResearchObservation(ctx, "packages.publish", "", "", map[string]any{"package_id": req.IdempotencyKey, "organization_id": req.OrganizationID, "rule_count": len(req.Entries)})
	defer func() { observation.Finish(resultErr) }()
	caller, err := writingPackagePublisher(ctx)
	if err != nil {
		return nil, err
	}
	if parsed, err := uuid.Parse(req.IdempotencyKey); err != nil || parsed.String() != req.IdempotencyKey {
		return nil, researchInput("分享请求标识无效，请重新打开发布窗口")
	}
	req.Name, req.Description = strings.TrimSpace(req.Name), strings.TrimSpace(req.Description)
	if req.Name == "" || len([]rune(req.Name)) > 80 || len([]rune(req.Description)) > 400 || !req.ConfirmNoSource || len(req.Entries) == 0 || len(req.Entries) > 20 {
		return nil, researchInput("请填写分享包名称，选择 1–20 条经验，并确认分享范围与脱敏内容")
	}
	seen := map[string]bool{}
	for i := range req.Entries {
		entry := &req.Entries[i]
		entry.Name, entry.Instruction = strings.TrimSpace(entry.Name), strings.TrimSpace(entry.Instruction)
		if entry.SourceRuleID == "" || seen[entry.SourceRuleID] || entry.SourceVersion < 1 || !entry.Reviewed {
			return nil, researchInput("请逐条审阅经验；不接受重复条目、未确认的审阅或缺失版本")
		}
		seen[entry.SourceRuleID] = true
		if err := validateWritingRule(entry.Name, entry.Instruction, ""); err != nil {
			return nil, err
		}
	}
	raw, _ := json.Marshal(req)
	digest := sha256.Sum256(raw)
	hash := hex.EncodeToString(digest[:])
	var result *types.ResearchWritingPackage
	err = s.db.WithContext(ctx).Transaction(func(tx *gorm.DB) error {
		scoped := *s
		scoped.db = tx
		var existing types.ResearchWritingPackage
		err := tx.First(&existing, "id = ?", req.IdempotencyKey).Error
		if err == nil {
			if existing.TenantID != caller.TenantID || existing.RequestHash != hash {
				return ErrResearchConflict
			}
			result = &existing
			return nil
		}
		if !errors.Is(err, gorm.ErrRecordNotFound) {
			return err
		}
		allowed, err := scoped.writingPackageMember(ctx, req.OrganizationID, caller.TenantID, types.OrgRoleEditor)
		if err != nil {
			return err
		}
		if !allowed {
			return access.ErrForbidden
		}
		// Membership deletion waits for publication's transaction to complete.
		var membership types.OrganizationTenantMember
		if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Where("organization_id = ? AND tenant_id = ?", req.OrganizationID, caller.TenantID).First(&membership).Error; err != nil {
			return err
		}
		if !membership.Role.HasPermission(types.OrgRoleEditor) {
			return access.ErrForbidden
		}
		originals := []types.ResearchWritingRuleSnapshot{}
		rules := []*types.ResearchWritingRule{}
		provenance := []map[string]any{}
		for _, entry := range req.Entries {
			var source types.ResearchWritingRule
			if err := tx.First(&source, "id = ?", entry.SourceRuleID).Error; err != nil {
				if errors.Is(err, gorm.ErrRecordNotFound) {
					return access.ErrNotFound
				}
				return err
			}
			// Receiving a package or a shared KB is not permission to redistribute it.
			if source.TenantID != caller.TenantID || source.PackageID != "" || source.KnowledgeBaseID == "" {
				return access.ErrForbidden
			}
			sourceCtx, _, err := scoped.authorize(ctx, source.KnowledgeBaseID, true)
			if err != nil {
				return err
			}
			if err := scoped.validateWritingRuleSource(sourceCtx, source.KnowledgeBaseID, &source); err != nil {
				return err
			}
			if source.Status != "active" || source.Version != entry.SourceVersion {
				return fmt.Errorf("%w: 原经验已变化或撤销，请重新挑选并审阅", ErrResearchConflict)
			}
			originals = append(originals, types.ResearchWritingRuleSnapshot{KnowledgeBaseID: source.KnowledgeBaseID, ID: source.ID, Version: source.Version, Name: source.Name, Instruction: source.Instruction})
			provenance = append(provenance, map[string]any{"source_rule_id": source.ID, "source_version": source.Version})
			rules = append(rules, &types.ResearchWritingRule{ID: uuid.NewString(), TenantID: caller.TenantID, PackageID: req.IdempotencyKey, Name: entry.Name, Instruction: entry.Instruction, TemplateID: source.TemplateID, Status: "active", Version: 1, CreatedBy: caller.UserID})
		}
		if err := checkWritingSnapshotRows(tx, "", originals); err != nil {
			return err
		}
		audit, _ := json.Marshal(provenance)
		pack := &types.ResearchWritingPackage{ID: req.IdempotencyKey, TenantID: caller.TenantID, OrganizationID: req.OrganizationID, Name: req.Name, Description: req.Description, Status: "published", Version: 1, Provenance: audit, RequestHash: hash, ReviewedBy: caller.UserID}
		created := tx.Clauses(clause.OnConflict{DoNothing: true}).Create(pack)
		if created.Error != nil {
			return created.Error
		}
		if created.RowsAffected == 0 {
			if err := tx.First(&existing, "id = ?", req.IdempotencyKey).Error; err != nil {
				return err
			}
			if existing.TenantID != caller.TenantID || existing.RequestHash != hash {
				return ErrResearchConflict
			}
			result = &existing
			return nil
		}
		if err := tx.Create(&rules).Error; err != nil {
			return err
		}
		result = pack
		return nil
	})
	return result, err
}

func (s *ResearchDraftService) RevokeWritingPackage(ctx context.Context, id string, req ResearchWritingPackageDecision) (resultPack *types.ResearchWritingPackage, resultErr error) {
	ctx, observation := startResearchObservation(ctx, "packages.revoke", "", "", map[string]any{"package_id": id, "base_version": req.BaseVersion})
	defer func() { observation.Finish(resultErr) }()
	caller, err := writingPackagePublisher(ctx)
	if err != nil {
		return nil, err
	}
	var pack types.ResearchWritingPackage
	err = s.db.WithContext(ctx).Transaction(func(tx *gorm.DB) error {
		if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).First(&pack, "id = ? AND tenant_id = ?", id, caller.TenantID).Error; err != nil {
			if errors.Is(err, gorm.ErrRecordNotFound) {
				return access.ErrNotFound
			}
			return err
		}
		if req.BaseVersion != pack.Version || pack.Status != "published" {
			return ErrResearchConflict
		}
		var rules []types.ResearchWritingRule
		if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Where("package_id = ?", id).Order("id ASC").Find(&rules).Error; err != nil {
			return err
		}
		now := time.Now()
		if err := tx.Model(&types.ResearchWritingRule{}).Where("package_id = ?", id).Updates(map[string]any{"status": "revoked", "version": gorm.Expr("version + 1"), "updated_at": now}).Error; err != nil {
			return err
		}
		pack.Status = "revoked"
		pack.Version++
		pack.UpdatedAt = now
		return tx.Model(&types.ResearchWritingPackage{}).Where("id = ?", id).Updates(map[string]any{"status": pack.Status, "version": pack.Version, "updated_at": now}).Error
	})
	return &pack, err
}

func (s *ResearchDraftService) writingPackageLibraries(ctx context.Context) ([]ResearchWritingLibrary, error) {
	caller := types.CallerFromContext(ctx).Normalize()
	var packs []types.ResearchWritingPackage
	// Only own packages and memberships are enumerated, never a global list.
	memberOrgs := s.db.Model(&types.OrganizationTenantMember{}).Select("organization_id").Where("tenant_id = ?", caller.TenantID)
	if err := s.db.WithContext(ctx).Where("tenant_id = ? OR (status = ? AND organization_id IN (?))", caller.TenantID, "published", memberOrgs).Order("created_at DESC, id ASC").Find(&packs).Error; err != nil {
		return nil, err
	}
	result := []ResearchWritingLibrary{}
	for _, pack := range packs {
		_, err := s.authorizeWritingPackage(ctx, pack.ID, true)
		available := err == nil
		if err != nil && !errors.Is(err, access.ErrForbidden) && !errors.Is(err, access.ErrNotFound) && !errors.Is(err, ErrResearchConflict) {
			return nil, err
		}
		manage := pack.TenantID == caller.TenantID && caller.Role.HasPermission(types.TenantRoleAdmin) && caller.UserID != ""
		if !available && !manage {
			continue
		}
		var org types.Organization
		// Management of withdrawn/deleted-team packages remains possible for sender.
		err = s.db.WithContext(ctx).Select("id", "name").First(&org, "id = ?", pack.OrganizationID).Error
		if err != nil && !errors.Is(err, gorm.ErrRecordNotFound) {
			return nil, err
		}
		rules := []*types.ResearchWritingRule{}
		if available || manage {
			if err := s.db.WithContext(ctx).Where("package_id = ?", pack.ID).Order("created_at ASC, id ASC").Find(&rules).Error; err != nil {
				return nil, err
			}
			for _, rule := range rules {
				// Defense in depth: package DTOs never reveal internal provenance or authors.
				rule.SourcePageID = ""
				rule.SourceProposalID = ""
				rule.SourceEventID = ""
				rule.Metadata = nil
				rule.CreatedBy = ""
				rule.KnowledgeBaseID = ""
				if !available {
					rule.Status = "revoked"
				}
			}
		}
		result = append(result, ResearchWritingLibrary{PackageID: pack.ID, Name: pack.Name, Description: pack.Description, OrganizationID: pack.OrganizationID, OrganizationName: org.Name, Shared: pack.TenantID != caller.TenantID, CanManage: manage, PackageVersion: pack.Version, PackageStatus: pack.Status, Available: available, Rules: rules})
	}
	return result, nil
}
