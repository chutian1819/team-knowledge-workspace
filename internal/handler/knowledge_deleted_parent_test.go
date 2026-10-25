package handler

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/Tencent/WeKnora/internal/middleware"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
)

type parentCheckedKnowledgeStub struct {
	scopedKnowledgeStub
}

func (s *parentCheckedKnowledgeStub) GetKnowledgeBatchWithSharedAccess(context.Context, uint64, []string) ([]*types.Knowledge, error) {
	return s.knowledges, nil
}

type liveParentKBStub struct {
	interfaces.KnowledgeBaseService
	db *gorm.DB
}

func (s *liveParentKBStub) GetKnowledgeBasesByIDsOnly(ctx context.Context, ids []string) ([]*types.KnowledgeBase, error) {
	var rows []*types.KnowledgeBase
	err := s.db.WithContext(ctx).Where("id IN ?", ids).Find(&rows).Error
	return rows, err
}

func TestKnowledgeBatchRejectsSoftDeletedParentForOwnerAndAgent(t *testing.T) {
	gin.SetMode(gin.TestMode)
	for _, agent := range []bool{false, true} {
		name := "owner"
		if agent {
			name = "shared-agent"
		}
		t.Run(name, func(t *testing.T) {
			db, err := gorm.Open(sqlite.Open(":memory:"), &gorm.Config{})
			require.NoError(t, err)
			sqlDB, err := db.DB()
			require.NoError(t, err)
			t.Cleanup(func() { _ = sqlDB.Close() })
			require.NoError(t, db.Exec(`CREATE TABLE knowledge_bases (id TEXT PRIMARY KEY, tenant_id INTEGER, deleted_at DATETIME)`).Error)
			require.NoError(t, db.Exec(`INSERT INTO knowledge_bases (id, tenant_id) VALUES ('kb', 7)`).Error)
			kg := &parentCheckedKnowledgeStub{scopedKnowledgeStub: scopedKnowledgeStub{knowledges: []*types.Knowledge{
				{ID: "doc", TenantID: 7, KnowledgeBaseID: "kb"},
				{ID: "wrong-tenant", TenantID: 8, KnowledgeBaseID: "kb"},
			}}}
			h := &KnowledgeHandler{kgService: kg, kbService: &liveParentKBStub{db: db}}
			query := "?ids=doc&ids=wrong-tenant"
			caller := uint64(7)
			if agent {
				caller = 1
				query += "&agent_id=agent&agent_source_tenant_id=7"
				h.agentShareService = &scopedAgentStub{agent: &types.CustomAgent{
					ID: "agent", TenantID: 7, Config: types.CustomAgentConfig{KBSelectionMode: "selected", KnowledgeBases: []string{"kb"}},
				}}
			}
			r := gin.New()
			r.Use(middleware.ErrorHandler(), func(c *gin.Context) {
				c.Set(types.TenantIDContextKey.String(), caller)
				c.Request = c.Request.WithContext(types.WithCaller(c.Request.Context(), types.Caller{TenantID: caller, UserID: "user", Role: types.TenantRoleAdmin}))
				c.Next()
			})
			r.GET("/batch", h.GetKnowledgeBatch)
			read := func() []types.Knowledge {
				w := httptest.NewRecorder()
				r.ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/batch"+query, nil))
				require.Equal(t, http.StatusOK, w.Code, w.Body.String())
				var response struct {
					Data []types.Knowledge `json:"data"`
				}
				require.NoError(t, json.Unmarshal(w.Body.Bytes(), &response))
				return response.Data
			}
			rows := read()
			require.Len(t, rows, 1)
			require.Equal(t, "doc", rows[0].ID)
			require.NoError(t, db.Where("id = ?", "kb").Delete(&types.KnowledgeBase{}).Error)
			require.Empty(t, read(), "surviving child rows must not expose a deleted library")
		})
	}
}

func TestBatchDownloadKnowledgeRejectsMissingParentBeforeOpeningFiles(t *testing.T) {
	svc := &downloadKnowledgeStub{items: []*types.Knowledge{{ID: "doc", TenantID: 7, KnowledgeBaseID: "kb-1", FilePath: "stored"}}}
	w := runBatchDownload(t, svc, []string{"doc"}, nil, nil, nil)
	require.Equal(t, http.StatusNotFound, w.Code, w.Body.String())
	require.Empty(t, svc.opened)
}
