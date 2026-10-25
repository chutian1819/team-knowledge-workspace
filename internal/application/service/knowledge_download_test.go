package service

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"testing"
	"time"

	"github.com/Tencent/WeKnora/internal/application/access"
	"github.com/Tencent/WeKnora/internal/application/repository"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/stretchr/testify/require"
)

type downloadChunks struct{ interfaces.ChunkRepository }

func (downloadChunks) ListAllChunksByKnowledgeID(_ context.Context, tenant uint64, id string) ([]*types.Chunk, error) {
	return []*types.Chunk{{ID: "chunk-" + id, KnowledgeID: id, TenantID: tenant, ChunkIndex: 0, ChunkType: types.ChunkTypeText, Content: "正文-" + id}}, nil
}

func TestKnowledgeDownloadScopesAndPortablePackage(t *testing.T) {
	for _, scenario := range []struct {
		scope, folder string
		ids, want     []string
	}{
		{"selected", "", []string{"a", "a", "web"}, []string{"a", "web"}},
		{"folder", "报告/研发", nil, []string{"a", "b"}},
		{"folder", "100%_资料", nil, []string{"percent"}},
		{"all", "", nil, []string{"a", "b", "c", "percent", "web"}},
	} {
		t.Run(scenario.scope+scenario.folder, func(t *testing.T) {
			ctx, s := researchDraftHarness(t)
			require.NoError(t, s.db.AutoMigrate(&types.Knowledge{}))
			items := []*types.Knowledge{
				{ID: "a", TenantID: 1, KnowledgeBaseID: "research-kb", Title: "报告", FileName: "原件.txt", FilePath: "stored", FolderPath: "报告/研发"},
				{ID: "b", TenantID: 1, KnowledgeBaseID: "research-kb", Title: "嵌套", FolderPath: "报告/研发/子目录"},
				{ID: "c", TenantID: 1, KnowledgeBaseID: "research-kb", FolderPath: "报告/研发2"},
				{ID: "percent", TenantID: 1, KnowledgeBaseID: "research-kb", FolderPath: "100%_资料"},
				{ID: "web", TenantID: 1, KnowledgeBaseID: "research-kb", Type: "url", Source: "https://example.com", Title: "网页"},
				{ID: "foreign", TenantID: 2, KnowledgeBaseID: "other"},
			}
			require.NoError(t, s.db.Create(items).Error)
			s.task = &researchQueueFixture{}
			s.chunks = downloadChunks{}
			s.files = &researchFileFixture{data: map[string][]byte{"stored": []byte("原始文件字节")}}
			job, err := s.RequestAssetExport(ctx, "research-kb", types.KnowledgeDownloadOptions{Scope: scenario.scope, IDs: scenario.ids, FolderPath: scenario.folder, Mode: "agent"})
			require.NoError(t, err)
			require.ElementsMatch(t, scenario.want, []string(job.SourceIDs))
			data, err := s.buildAssetArchive(ctx, job)
			require.NoError(t, err)
			archive, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
			require.NoError(t, err)
			for _, name := range []string{"manifest.json", "AGENT_README.md", "README.txt"} {
				_, err := archive.Open(name)
				require.NoError(t, err)
			}
			for _, id := range scenario.want {
				f, err := archive.Open("markdown/" + id + ".md")
				require.NoError(t, err)
				body, err := io.ReadAll(f)
				require.NoError(t, err)
				require.NoError(t, f.Close())
				require.Equal(t, "正文-"+id+"\n\n", string(body))
			}
			if scenario.scope != "folder" || scenario.folder == "报告/研发" {
				f, err := archive.Open("originals/报告/研发/原件.txt")
				require.NoError(t, err)
				body, _ := io.ReadAll(f)
				f.Close()
				require.Equal(t, "原始文件字节", string(body))
			}
		})
	}
}

func TestKnowledgeDownloadRejectsForeignAndAmbiguousSelection(t *testing.T) {
	ctx, s := researchDraftHarness(t)
	require.NoError(t, s.db.AutoMigrate(&types.Knowledge{}))
	s.task = &researchQueueFixture{}
	for _, options := range []types.KnowledgeDownloadOptions{
		{Scope: "selected", IDs: []string{"foreign"}}, {Scope: "selected"}, {Scope: "folder"},
		{Scope: "all", IDs: []string{"foreign"}}, {Scope: "all", Mode: "unknown"}, {Scope: "unknown"},
	} {
		_, err := s.RequestAssetExport(ctx, "research-kb", options)
		require.Error(t, err)
	}
}

func TestDownloadPermissionRevocationBlocksExistingArchive(t *testing.T) {
	ctx, s := researchDraftHarness(t)
	share := &downloadResearchShare{allowed: true}
	s.shares = share
	reader := types.WithCaller(ctx, types.Caller{TenantID: 2, Role: types.TenantRoleViewer})
	job := &types.ResearchExport{ID: "ready-archive", KnowledgeBaseID: "research-kb", Format: "zip", Status: "ready", FilePath: "archive.zip"}
	require.NoError(t, s.db.Create(job).Error)
	s.files = &researchFileFixture{data: map[string][]byte{"archive.zip": []byte("archive")}}
	_, _, err := s.authorizeAssets(reader, "research-kb")
	require.NoError(t, err)
	file, _, err := s.DownloadExport(reader, "research-kb", job.ID)
	require.NoError(t, err)
	require.NoError(t, file.Close())
	share.allowed = false
	_, _, err = s.authorizeAssets(reader, "research-kb")
	require.ErrorIs(t, err, access.ErrForbidden)
	_, _, err = s.DownloadExport(reader, "research-kb", job.ID)
	require.ErrorIs(t, err, access.ErrForbidden)
}

type downloadResearchShare struct {
	interfaces.KBShareService
	allowed bool
}

func (*downloadResearchShare) CheckTenantKBPermission(context.Context, string, uint64, types.TenantRole) (types.OrgMemberRole, bool, error) {
	return types.OrgRoleViewer, true, nil
}
func (s *downloadResearchShare) CheckTenantKBDownload(context.Context, string, uint64) (bool, error) {
	return s.allowed, nil
}

func TestDownloadShareFlagCanBeRevokedInStorage(t *testing.T) {
	_, s := researchDraftHarness(t)
	require.NoError(t, s.db.AutoMigrate(&types.KnowledgeBaseShare{}))
	repo := repository.NewKBShareRepository(s.db)
	share := &types.KnowledgeBaseShare{ID: "share", KnowledgeBaseID: "kb", OrganizationID: "org", Permission: types.OrgRoleViewer, AllowDownload: true}
	require.NoError(t, repo.Create(context.Background(), share))
	share.AllowDownload = false
	require.NoError(t, repo.Update(context.Background(), share))
	loaded, err := repo.GetByID(context.Background(), share.ID)
	require.NoError(t, err)
	require.False(t, loaded.AllowDownload)
}

func TestDownloadShareManagementCannotEscalateFromReceivingOrganization(t *testing.T) {
	for _, tc := range []struct {
		name, user string
		tenant     uint64
		allow      bool
		denied     bool
	}{
		{"source grants a read-only share", "sharer", 10, true, false},
		{"receiving admin cannot grant", "org-admin", 20, true, true},
		{"receiving admin can revoke", "org-admin", 20, false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			repo := &shareMgmtKBShareRepo{share: &types.KnowledgeBaseShare{ID: "share", SourceTenantID: 10, SharedByUserID: "sharer", OrganizationID: "org", Permission: types.OrgRoleViewer}}
			s := &kbShareService{shareRepo: repo, orgRepo: shareMgmtOrgRepo{}}
			err := s.UpdateSharePermission(shareMgmtCtx(types.TenantRoleAdmin), "share", types.OrgRoleViewer, tc.user, tc.tenant, &tc.allow)
			if tc.denied {
				require.ErrorIs(t, err, ErrSharePermissionDenied)
				require.False(t, repo.updated)
			} else {
				require.NoError(t, err)
				require.True(t, repo.updated)
			}
		})
	}
}

func TestDownloadGrantLapsesWithOrganizationMembership(t *testing.T) {
	org := &types.Organization{ID: "org"}
	s := &kbShareService{orgRepo: shareMgmtOrgRepo{}, shareRepo: &lapsedShareRepo{shares: []*types.KnowledgeBaseShare{
		{OrganizationID: "org", SourceTenantID: 50, AllowDownload: true, Organization: org},
		{OrganizationID: "org", SourceTenantID: 10, AllowDownload: true},
		{OrganizationID: "org", SourceTenantID: 10, AllowDownload: false, Organization: org},
	}}}
	allowed, err := s.CheckTenantKBDownload(context.Background(), "kb", 30)
	require.NoError(t, err)
	require.False(t, allowed)
	s.shareRepo = &lapsedShareRepo{shares: []*types.KnowledgeBaseShare{{OrganizationID: "org", SourceTenantID: 10, AllowDownload: true, Organization: org}}}
	allowed, err = s.CheckTenantKBDownload(context.Background(), "kb", 30)
	require.NoError(t, err)
	require.True(t, allowed)
	allowed, err = s.CheckTenantKBDownload(context.Background(), "kb", 40)
	require.NoError(t, err)
	require.False(t, allowed)
}

func TestKnowledgeOriginalOnlyPackageListsMissingOriginals(t *testing.T) {
	ctx, s := researchDraftHarness(t)
	require.NoError(t, s.db.AutoMigrate(&types.Knowledge{}))
	meta, _ := json.Marshal(types.ManualKnowledgeMetadata{Content: "# 笔记"})
	items := []*types.Knowledge{{ID: "note", TenantID: 1, KnowledgeBaseID: "research-kb", Type: types.KnowledgeTypeManual, Title: "笔记", Metadata: meta}, {ID: "web", TenantID: 1, KnowledgeBaseID: "research-kb", Type: "url"}}
	require.NoError(t, s.db.Create(items).Error)
	s.task = &researchQueueFixture{}
	job, err := s.RequestAssetExport(ctx, "research-kb", types.KnowledgeDownloadOptions{Scope: "all", Mode: "originals"})
	require.NoError(t, err)
	data, err := s.buildAssetArchive(ctx, job)
	require.NoError(t, err)
	archive, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	require.NoError(t, err)
	f, err := archive.Open("originals/笔记.md")
	require.NoError(t, err)
	f.Close()
	f, err = archive.Open("manifest.json")
	require.NoError(t, err)
	body, _ := io.ReadAll(f)
	f.Close()
	require.Contains(t, string(body), "no_original_file")
}

func TestKnowledgeDownloadQueuedAPIKeyRechecksRevocation(t *testing.T) {
	ctx, s := researchDraftHarness(t)
	require.NoError(t, s.db.AutoMigrate(&types.Knowledge{}, &types.TenantAPIKey{}))
	tenantID := uint64(1)
	key := &types.TenantAPIKey{ID: 7, TenantID: &tenantID, Name: "retrieval", KeyHash: "download-test", Capabilities: types.StringArray{"retrieve"}, KnowledgeBaseIDs: types.StringArray{"research-kb"}}
	require.NoError(t, s.db.Create(key).Error)
	ctx = types.WithCaller(ctx, types.Caller{TenantID: 1, UserID: "system-1", Role: types.TenantRoleViewer})
	ctx = types.WithTenantAPIKeyScope(ctx, types.TenantAPIKeyScope{KeyID: key.ID, Capabilities: key.Capabilities, KnowledgeBaseIDs: key.KnowledgeBaseIDs})
	require.NoError(t, s.db.Create(&types.Knowledge{ID: "note", TenantID: 1, KnowledgeBaseID: "research-kb", Type: "url"}).Error)
	queue := &researchQueueFixture{}
	s.task = queue
	s.chunks = downloadChunks{}
	s.files = &researchFileFixture{}
	job, err := s.RequestAssetExport(ctx, "research-kb")
	require.NoError(t, err)
	require.NoError(t, s.HandleResearchExport(context.Background(), queue.task))
	var ready types.ResearchExport
	require.NoError(t, s.db.First(&ready, "id = ?", job.ID).Error)
	require.Equal(t, "ready", ready.Status)
	job, err = s.RequestAssetExport(ctx, "research-kb")
	require.NoError(t, err)
	require.NoError(t, s.db.Model(key).Update("revoked_at", time.Now()).Error)
	require.Error(t, s.HandleResearchExport(context.Background(), queue.task))
	ready = types.ResearchExport{}
	require.NoError(t, s.db.First(&ready, "id = ?", job.ID).Error)
	require.Equal(t, "failed", ready.Status)
}
