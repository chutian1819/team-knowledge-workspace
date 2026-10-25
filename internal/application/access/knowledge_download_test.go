package access

import (
	"context"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"testing"
)

type downloadLookup struct {
	shareLookup
	allowed bool
}

func (s *downloadLookup) CheckTenantKBDownload(context.Context, string, uint64) (bool, error) {
	return s.allowed, nil
}

func TestDownloadPermissionDoesNotGrantEditing(t *testing.T) {
	caller := types.Caller{TenantID: 2, UserID: "reader", Role: types.TenantRoleViewer}
	ctx := types.WithCaller(context.Background(), caller)
	kb := &types.KnowledgeBase{ID: "kb", TenantID: 1}
	shares := &downloadLookup{shareLookup: shareLookup{permission: types.OrgRoleViewer}, allowed: true}
	grant, err := ResolveKBDownload(ctx, KBRequest{Caller: caller}, kb, shares, nil)
	require.NoError(t, err)
	require.True(t, HasKBGrant(grant.Context(ctx), kb.ID, 1, types.OrgRoleViewer))
	require.False(t, HasKBGrant(grant.Context(ctx), kb.ID, 1, types.OrgRoleEditor))
	_, err = ResolveKB(ctx, KBRequest{Caller: caller}, kb, types.OrgRoleEditor, shares, nil)
	require.ErrorIs(t, err, ErrForbidden)
	shares.allowed = false
	_, err = ResolveKBDownload(ctx, KBRequest{Caller: caller}, kb, shares, nil)
	require.ErrorIs(t, err, ErrForbidden)
}

func TestDownloadCapabilityRequiresCurrentReadAccessAndAPIKeyScope(t *testing.T) {
	caller := types.Caller{TenantID: 2, Role: types.TenantRoleViewer}
	ctx := types.WithCaller(context.Background(), caller)
	kb := &types.KnowledgeBase{ID: "kb", TenantID: 1}
	shares := &downloadLookup{allowed: true}
	_, err := ResolveKBDownload(ctx, KBRequest{Caller: caller}, kb, shares, nil)
	require.ErrorIs(t, err, ErrForbidden)
	shares.permission = types.OrgRoleViewer
	ctx = types.WithTenantAPIKeyScope(ctx, types.TenantAPIKeyScope{KnowledgeBaseIDs: types.StringArray{"other"}})
	_, err = ResolveKBDownload(ctx, KBRequest{Caller: caller}, kb, shares, nil)
	require.Error(t, err)
}

func TestDownloadAPIKeyUsesRetrieveCapabilityWithoutEditingRole(t *testing.T) {
	caller := types.Caller{TenantID: 1, Role: types.TenantRoleViewer}
	ctx := types.WithCaller(context.Background(), caller)
	kb := &types.KnowledgeBase{ID: "kb", TenantID: 1}
	ctx = types.WithTenantAPIKeyScope(ctx, types.TenantAPIKeyScope{Capabilities: types.StringArray{"retrieve"}, KnowledgeBaseIDs: types.StringArray{"kb"}})
	grant, err := ResolveKBDownload(ctx, KBRequest{Caller: caller}, kb, nil, nil)
	require.NoError(t, err)
	require.False(t, HasKBGrant(grant.Context(ctx), "kb", 1, types.OrgRoleEditor))
}
