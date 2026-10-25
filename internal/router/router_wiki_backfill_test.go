package router

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Tencent/WeKnora/internal/config"
	"github.com/Tencent/WeKnora/internal/handler"
	"github.com/Tencent/WeKnora/internal/middleware"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

func TestWikiBackfillRegisteredRouteEnforcesOwnershipAndScope(t *testing.T) {
	for _, tc := range []struct {
		name  string
		role  types.TenantRole
		owner uint64
		scope *types.TenantAPIKeyScope
	}{
		{"viewer", types.TenantRoleViewer, 1, nil},
		{"contributor who did not create KB", types.TenantRoleContributor, 1, nil},
		{"admin of another tenant", types.TenantRoleAdmin, 2, nil},
		{"retrieve key", types.TenantRoleAdmin, 1, &types.TenantAPIKeyScope{Capabilities: types.StringArray{"retrieve"}, KnowledgeBaseIDs: types.StringArray{"kb"}}},
		{"ingest key outside KB scope", types.TenantRoleAdmin, 1, &types.TenantAPIKeyScope{Capabilities: types.StringArray{"ingest"}, KnowledgeBaseIDs: types.StringArray{"other"}}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			gin.SetMode(gin.TestMode)
			enabled := true
			guards := &rbacGuards{cfg: &config.Config{Tenant: &config.TenantConfig{EnableRBAC: &enabled}}, kbService: &stubWikiKBLookup{kbs: map[string]*types.KnowledgeBase{"kb": {ID: "kb", TenantID: tc.owner, CreatorID: "creator"}}}}
			guards.kbCreator = func(c *gin.Context) (string, error) {
				kb, err := guards.kbService.GetKnowledgeBaseByID(c.Request.Context(), c.Param("id"))
				if err != nil {
					return "", err
				}
				return kb.CreatorID, nil
			}
			r := gin.New()
			r.Use(middleware.ErrorHandler(), func(c *gin.Context) {
				ctx := types.WithCaller(c.Request.Context(), types.Caller{TenantID: 1, UserID: "non-owner", Role: tc.role})
				if tc.scope != nil {
					ctx = types.WithTenantAPIKeyScope(ctx, *tc.scope)
				}
				c.Request = c.Request.WithContext(ctx)
				c.Next()
			})
			// The zero handler would panic if a forbidden request passed the real
			// registered ownership/API-key/KB guards, making missing guards visible.
			RegisterKnowledgeRoutes(r.Group("/api/v1"), &handler.KnowledgeHandler{}, guards)
			rec := httptest.NewRecorder()
			req := httptest.NewRequest(http.MethodPost, "/api/v1/knowledge-bases/kb/wiki/ingest", strings.NewReader(`{"knowledge_ids":["doc"]}`))
			req.Header.Set("Content-Type", "application/json")
			r.ServeHTTP(rec, req)
			require.Equal(t, http.StatusForbidden, rec.Code, rec.Body.String())
		})
	}
}
