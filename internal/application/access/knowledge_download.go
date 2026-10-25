package access

import (
	"context"

	"github.com/Tencent/WeKnora/internal/types"
)

// KBDownloadLookup grants file egress independently of editing. Membership and
// revocation must be checked on every request, including queued exports.
type KBDownloadLookup interface {
	CheckTenantKBDownload(context.Context, string, uint64) (bool, error)
}

func ResolveKBDownload(ctx context.Context, request KBRequest, kb *types.KnowledgeBase, shares KBShareLookup, agents AgentShareLookup) (*KBAccess, error) {
	grant, err := ResolveKB(ctx, request, kb, types.OrgRoleViewer, shares, agents)
	if err != nil {
		return nil, err
	}
	// Machine principals remain bounded by retrieve and their KB allow-list.
	scope, machine := types.TenantAPIKeyScopeFromContext(ctx)
	if machine && !scope.HasCapability(types.APIKeyCapabilityRetrieve) {
		return nil, ErrForbidden
	}
	if kb.TenantID == request.Caller.TenantID {
		if machine {
			return grant, nil
		}
		if request.Caller.Role.HasPermission(types.TenantRoleContributor) {
			return grant, nil
		}
		return nil, ErrForbidden
	}
	if downloads, ok := shares.(KBDownloadLookup); ok {
		allowed, err := downloads.CheckTenantKBDownload(ctx, kb.ID, request.Caller.TenantID)
		if err != nil {
			return nil, err
		}
		if allowed {
			return grant, nil
		}
		return nil, ErrForbidden
	}
	// Compatibility for older policy adapters. Production sharing implements
	// KBDownloadLookup; merely having access through an agent never suffices.
	if shares != nil && request.Caller.Role.HasPermission(types.TenantRoleContributor) {
		permission, shared, err := shares.CheckTenantKBPermission(ctx, kb.ID, request.Caller.TenantID, request.Caller.Role)
		if err != nil {
			return nil, err
		}
		if shared && permission.HasPermission(types.OrgRoleEditor) {
			return grant, nil
		}
	}
	return nil, ErrForbidden
}
