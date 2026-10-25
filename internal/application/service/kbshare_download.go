package service

import (
	"context"
	"github.com/Tencent/WeKnora/internal/types"
)

func shareDownloadDefault(permission types.OrgMemberRole, options []*bool) bool {
	if len(options) > 0 && options[0] != nil {
		return *options[0]
	}
	return permission.HasPermission(types.OrgRoleEditor)
}

func (s *kbShareService) CheckTenantKBDownload(ctx context.Context, kbID string, tenantID uint64) (bool, error) {
	shares, err := s.shareRepo.ListByKnowledgeBase(ctx, kbID)
	if err != nil {
		return false, err
	}
	for _, share := range shares {
		if !share.AllowDownload || share.Organization == nil {
			continue
		}
		if _, err := s.orgRepo.GetTenantMember(ctx, share.OrganizationID, share.SourceTenantID); err != nil {
			continue
		}
		if _, err := s.orgRepo.GetTenantMember(ctx, share.OrganizationID, tenantID); err == nil {
			return true, nil
		}
	}
	return false, nil
}
