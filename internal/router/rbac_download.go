package router

import (
	"github.com/Tencent/WeKnora/internal/middleware"
	"github.com/gin-gonic/gin"
)

func (g *rbacGuards) KBAccessDownload(param string) gin.HandlerFunc {
	return middleware.RequireKBDownload(middleware.KBIDFromParam(param), g.kbService, g.kbShareService, g.agentShareService)
}

func (g *rbacGuards) KBDownloadFromKnowledgeIDParam(param string) gin.HandlerFunc {
	return middleware.RequireKBDownload(middleware.KBIDFromKnowledgeIDParam(param, g.knowledgeService), g.kbService, g.kbShareService, g.agentShareService)
}
