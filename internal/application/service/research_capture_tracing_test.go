package service

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Tencent/WeKnora/internal/tracing/langfuse"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/gin-gonic/gin"
	"github.com/hibiken/asynq"
	"github.com/stretchr/testify/require"
	tracepb "go.opentelemetry.io/proto/otlp/trace/v1"
)

// Verify the real HTTP middleware, capture enqueue and worker middleware as a
// single wire path. The receiver is local; no production jobs or models run.
func TestResearchCaptureTracingConnectsHTTPEnqueueAndWorker(t *testing.T) {
	mgr, exported, _ := researchTraceReceiver(t, false)
	queue := &researchQueueFixture{}
	svc := &ResearchCaptureService{queue: queue}
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.Use(func(c *gin.Context) {
		c.Request = c.Request.WithContext(context.WithValue(c.Request.Context(), types.UserIDContextKey, "capture-author"))
		c.Next()
	}, langfuse.GinMiddleware())
	router.POST("/api/v1/research/capture/:kb_id/bookmarks/import", func(c *gin.Context) {
		require.NoError(t, svc.enqueue(c.Request.Context(), &types.ResearchCaptureJob{ID: "capture-job", TenantID: 1}))
		c.Status(http.StatusAccepted)
	})
	response := httptest.NewRecorder()
	router.ServeHTTP(response, httptest.NewRequest(http.MethodPost, "/api/v1/research/capture/source/bookmarks/import?token=private-query-marker", nil))
	require.Equal(t, http.StatusAccepted, response.Code)
	require.NotNil(t, queue.task)
	var payload researchCapturePayload
	require.NoError(t, json.Unmarshal(queue.task.Payload(), &payload))
	require.Equal(t, "capture-job", payload.ID)
	require.Equal(t, uint64(1), payload.TenantID)
	require.NotEmpty(t, payload.LangfuseTraceparent)
	require.Equal(t, "capture-author", payload.LangfuseUserID)

	workerErr := errors.New("private-provider-error-marker")
	worker := langfuse.AsynqMiddleware()(asynq.HandlerFunc(func(ctx context.Context, _ *asynq.Task) error {
		_, child := mgr.StartGeneration(ctx, langfuse.GenerationOptions{Name: "capture-model", Model: "test-model"})
		child.Finish(nil, nil, workerErr)
		return workerErr
	}))
	require.ErrorIs(t, worker.ProcessTask(context.Background(), queue.task), workerErr)
	require.NoError(t, mgr.Shutdown(context.Background()))
	spans := map[string]*tracepb.Span{}
	for _, span := range exported() {
		spans[span.Name] = span
		for _, attr := range span.Attributes {
			require.NotContains(t, attr.Value.GetStringValue(), "private-query-marker")
			require.NotContains(t, attr.Value.GetStringValue(), "private-provider-error-marker")
		}
		require.NotContains(t, span.GetStatus().GetMessage(), "private-provider-error-marker")
	}
	root := spans["POST /api/v1/research/capture/:kb_id/bookmarks/import"]
	background := spans["asynq.research:capture"]
	model := spans["capture-model"]
	require.NotNil(t, root)
	require.NotNil(t, background)
	require.NotNil(t, model)
	require.Equal(t, root.TraceId, background.TraceId)
	require.Equal(t, root.SpanId, background.ParentSpanId)
	require.Equal(t, background.SpanId, model.ParentSpanId)
}

func TestResearchCaptureTracingDisabledKeepsLegacyPayload(t *testing.T) {
	_, err := langfuse.Init(langfuse.Config{})
	require.NoError(t, err)
	task := researchCaptureTask(context.Background(), &types.ResearchCaptureJob{ID: "job", TenantID: 7})
	require.JSONEq(t, `{"id":"job","tenant_id":7}`, string(task.Payload()))
	require.False(t, strings.Contains(string(task.Payload()), "langfuse"))
}
