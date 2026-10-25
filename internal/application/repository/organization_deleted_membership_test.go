package repository

import (
	"context"
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
)

// Membership rows can outlive a soft-deleted organization. They must not
// continue to authorize roster/share access or appear in batch permission maps.
func TestOrganizationMembershipReadsRejectDeletedOrMissingParents(t *testing.T) {
	db, err := gorm.Open(sqlite.Open(":memory:"), &gorm.Config{})
	require.NoError(t, err)
	sqlDB, err := db.DB()
	require.NoError(t, err)
	t.Cleanup(func() { _ = sqlDB.Close() })
	require.NoError(t, db.Exec(`CREATE TABLE organizations (id TEXT PRIMARY KEY, deleted_at DATETIME)`).Error)
	require.NoError(t, db.Exec(`CREATE TABLE organization_tenant_members (
		id TEXT PRIMARY KEY, organization_id TEXT, tenant_id INTEGER, role TEXT,
		representative_user_id TEXT, joined_at DATETIME, created_at DATETIME, updated_at DATETIME
	)`).Error)
	require.NoError(t, db.Exec(`INSERT INTO organizations (id, deleted_at) VALUES ('live', NULL), ('deleted', CURRENT_TIMESTAMP)`).Error)
	for _, orgID := range []string{"live", "deleted", "missing"} {
		require.NoError(t, db.Create(&types.OrganizationTenantMember{
			ID: "member-" + orgID, OrganizationID: orgID, TenantID: 1, Role: types.OrgRoleAdmin,
		}).Error)
	}
	repo := &organizationRepository{db: db}
	ctx := context.Background()
	for _, orgID := range []string{"deleted", "missing"} {
		t.Run(orgID, func(t *testing.T) {
			member, err := repo.GetTenantMember(ctx, orgID, 1)
			require.ErrorIs(t, err, ErrOrgMemberNotFound)
			require.Nil(t, member)
			members, err := repo.ListTenantMembers(ctx, orgID)
			require.NoError(t, err)
			require.Empty(t, members)
			count, err := repo.CountTenantMembers(ctx, orgID)
			require.NoError(t, err)
			require.Zero(t, count)
		})
	}
	member, err := repo.GetTenantMember(ctx, "live", 1)
	require.NoError(t, err)
	require.Equal(t, types.OrgRoleAdmin, member.Role)
	_, err = repo.GetTenantMember(ctx, "live", 2)
	require.ErrorIs(t, err, ErrOrgMemberNotFound)
	members, err := repo.ListTenantMembers(ctx, "live")
	require.NoError(t, err)
	require.Len(t, members, 1)
	count, err := repo.CountTenantMembers(ctx, "live")
	require.NoError(t, err)
	require.Equal(t, int64(1), count)
	byOrg, err := repo.ListTenantMembersByTenantForOrgs(ctx, 1, []string{"live", "deleted", "missing"})
	require.NoError(t, err)
	require.Len(t, byOrg, 1)
	require.Equal(t, "live", byOrg["live"].OrganizationID)
	byOrg, err = repo.ListTenantMembersByTenantForOrgs(ctx, 2, []string{"live", "deleted", "missing"})
	require.NoError(t, err)
	require.Empty(t, byOrg)
}
