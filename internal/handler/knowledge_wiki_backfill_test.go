package handler

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Tencent/WeKnora/internal/application/access"
	"github.com/Tencent/WeKnora/internal/config"
	"github.com/Tencent/WeKnora/internal/middleware"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

type wikiBackfillHandlerService struct {
	interfaces.KnowledgeService
	t      *testing.T
	tenant uint64
	called bool
	status string
}

func (s *wikiBackfillHandlerService) BackfillWikiIngest(ctx context.Context, kbID, knowledgeID string) (*types.WikiBackfillResult, error) {
	require.True(s.t, access.HasKBGrant(ctx, kbID, s.tenant, types.OrgRoleEditor))
	require.Equal(s.t, "doc", knowledgeID)
	s.called = true
	return &types.WikiBackfillResult{Status: s.status, KnowledgeID: knowledgeID, KnowledgeBaseID: kbID}, nil
}

func TestWikiBackfillHTTPAccessBodyAndDurableStatusContract(t *testing.T) {
	valid := `{"knowledge_ids":["doc"]}`
	for _, tc := range []struct {
		name         string
		owner        uint64
		permission   types.OrgMemberRole
		scope        *types.TenantAPIKeyScope
		body, status string
		want         int
	}{
		{"owner queues", 1, "", nil, valid, types.WikiBackfillQueued, 202},
		{"retry already queued", 1, "", nil, valid, types.WikiBackfillAlreadyQueued, 202},
		{"already generated", 1, "", nil, valid, types.WikiBackfillAlreadyGenerated, 200},
		{"shared admin", 2, types.OrgRoleAdmin, nil, valid, types.WikiBackfillQueued, 202},
		{"shared editor", 2, types.OrgRoleEditor, nil, valid, "", 403},
		{"shared viewer", 2, types.OrgRoleViewer, nil, valid, "", 403},
		{"unshared tenant", 2, "", nil, valid, "", 403},
		{"retrieve only key", 1, "", &types.TenantAPIKeyScope{Capabilities: types.StringArray{"retrieve"}, KnowledgeBaseIDs: types.StringArray{"kb-1"}}, valid, "", 403},
		{"wrong KB key", 1, "", &types.TenantAPIKeyScope{Capabilities: types.StringArray{"ingest"}, KnowledgeBaseIDs: types.StringArray{"other"}}, valid, "", 403},
		{"multiple documents", 1, "", nil, `{"knowledge_ids":["doc","other"]}`, "", 400},
		{"empty list", 1, "", nil, `{"knowledge_ids":[]}`, "", 400},
		{"empty ID", 1, "", nil, `{"knowledge_ids":[" "]}`, "", 400},
		{"malformed JSON", 1, "", nil, `{`, "", 400},
	} {
		t.Run(tc.name, func(t *testing.T) {
			gin.SetMode(gin.TestMode)
			kb := &vlmUpdateKBService{kb: &types.KnowledgeBase{ID: "kb-1", TenantID: tc.owner}}
			shares := &vlmUpdateShareStub{permission: tc.permission}
			svc := &wikiBackfillHandlerService{t: t, tenant: tc.owner, status: tc.status}
			h := &KnowledgeHandler{kgService: svc, kbService: kb, kbShareService: shares}
			r := gin.New()
			r.Use(middleware.ErrorHandler(), func(c *gin.Context) {
				ctx := types.WithCaller(c.Request.Context(), types.Caller{TenantID: 1, UserID: "owner", Role: types.TenantRoleAdmin})
				if tc.scope != nil {
					ctx = types.WithTenantAPIKeyScope(ctx, *tc.scope)
				}
				c.Request = c.Request.WithContext(ctx)
				c.Next()
			})
			enabled := true
			r.POST("/:id/wiki/ingest", middleware.RequireKBAccess(middleware.KBIDFromParam("id"), types.OrgRoleEditor, kb, shares, nil, &config.Config{Tenant: &config.TenantConfig{EnableRBAC: &enabled}}), h.BackfillWikiIngest)
			w := httptest.NewRecorder()
			req := httptest.NewRequest(http.MethodPost, "/kb-1/wiki/ingest", strings.NewReader(tc.body))
			req.Header.Set("Content-Type", "application/json")
			r.ServeHTTP(w, req)
			require.Equal(t, tc.want, w.Code, w.Body.String())
			require.Equal(t, tc.want < 300, svc.called)
			if svc.called {
				require.Contains(t, w.Body.String(), `"success":true`)
				require.Contains(t, w.Body.String(), `"knowledge_id":"doc"`)
				require.Contains(t, w.Body.String(), `"knowledge_base_id":"kb-1"`)
				require.Contains(t, w.Body.String(), `"status":"`+tc.status+`"`)
			}
		})
	}
}
