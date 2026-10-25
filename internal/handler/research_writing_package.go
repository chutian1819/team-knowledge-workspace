package handler

import (
	"github.com/Tencent/WeKnora/internal/application/service"
	"github.com/gin-gonic/gin"
)

func (h *ResearchDraftHandler) PublishWritingPackage(c *gin.Context) {
	var req service.ResearchWritingPackagePublish
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(400, gin.H{"error": "invalid request"})
		return
	}
	result, err := h.service.PublishWritingPackage(c.Request.Context(), req)
	researchResponse(c, result, err)
}

func (h *ResearchDraftHandler) RevokeWritingPackage(c *gin.Context) {
	var req service.ResearchWritingPackageDecision
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(400, gin.H{"error": "invalid request"})
		return
	}
	result, err := h.service.RevokeWritingPackage(c.Request.Context(), c.Param("package_id"), req)
	researchResponse(c, result, err)
}
