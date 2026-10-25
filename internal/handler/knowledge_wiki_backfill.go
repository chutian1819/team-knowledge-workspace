package handler

import (
	"net/http"
	"strings"

	apperrors "github.com/Tencent/WeKnora/internal/errors"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/gin-gonic/gin"
)

func (h *KnowledgeHandler) BackfillWikiIngest(c *gin.Context) {
	kb, _, _, _, err := h.validateKnowledgeBaseWriteAccessWithKBID(c, c.Param("id"))
	if err != nil {
		_ = c.Error(err)
		return
	}
	if _, err := kbSettingsAccess(c, kb); err != nil {
		_ = c.Error(err)
		return
	}
	var request struct {
		KnowledgeIDs []string `json:"knowledge_ids"`
	}
	if err := c.ShouldBindJSON(&request); err != nil || len(request.KnowledgeIDs) != 1 || strings.TrimSpace(request.KnowledgeIDs[0]) == "" {
		_ = c.Error(apperrors.NewBadRequestError("每次须指定一份来源文档"))
		return
	}
	backfiller, ok := h.kgService.(interfaces.WikiIngestBackfiller)
	if !ok {
		_ = c.Error(apperrors.NewServiceUnavailableError("Wiki 补建暂不可用"))
		return
	}
	result, err := backfiller.BackfillWikiIngest(c.Request.Context(), kb.ID, strings.TrimSpace(request.KnowledgeIDs[0]))
	if err != nil {
		_ = c.Error(err)
		return
	}
	status := http.StatusAccepted
	if result.Status == types.WikiBackfillAlreadyGenerated {
		status = http.StatusOK
	}
	c.JSON(status, gin.H{"success": true, "data": result})
}
