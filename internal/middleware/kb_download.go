package middleware

import (
	"errors"
	"github.com/Tencent/WeKnora/internal/application/access"
	apperrors "github.com/Tencent/WeKnora/internal/errors"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/gin-gonic/gin"
)

// RequireKBDownload never mints an Editor grant and remains enforced when the
// legacy RBAC rollout switch is off, just like RequireKBAccess.
func RequireKBDownload(resolve KBIDResolver, kbs KBLookup, shares interfaces.KBShareService, agents interfaces.AgentShareService) gin.HandlerFunc {
	return func(c *gin.Context) {
		id, err := resolve(c)
		if err != nil {
			abortDownloadError(c, err)
			return
		}
		kb, err := kbs.GetKnowledgeBaseByID(c.Request.Context(), id)
		if err != nil {
			abortDownloadError(c, err)
			return
		}
		if kb == nil {
			c.AbortWithError(404, apperrors.NewNotFoundError("Knowledge base not found"))
			return
		}
		grant, err := access.ResolveKBDownload(c.Request.Context(), KBAccessRequest(c), kb, shares, agents)
		if err != nil {
			abortDownloadError(c, err)
			return
		}
		c.Set(KBAccessContextKey, grant)
		c.Request = c.Request.WithContext(grant.Context(c.Request.Context()))
		// Preserve the authenticated tenant in Gin; grant scopes only the read.
		c.Next()
	}
}

func abortDownloadError(c *gin.Context, err error) {
	if app, ok := apperrors.IsAppError(err); ok {
		c.AbortWithError(app.HTTPCode, app)
		return
	}
	switch {
	case errors.Is(err, access.ErrUnauthorized):
		c.AbortWithError(401, apperrors.NewUnauthorizedError("Unauthorized"))
	case isResourceNotFound(err), errors.Is(err, access.ErrNotFound):
		c.AbortWithError(404, apperrors.NewNotFoundError("Knowledge base not found"))
	case errors.Is(err, access.ErrForbidden):
		c.AbortWithError(403, apperrors.NewForbiddenError("没有此知识库的下载权限"))
	default:
		c.AbortWithError(503, apperrors.NewInternalServerError("下载服务暂时不可用，请稍后重试"))
	}
}
