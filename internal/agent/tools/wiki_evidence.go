package tools

import (
	"context"
	"fmt"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
)

const wikiEvidenceMaxSourcesPerCall = 32
const wikiEvidenceFallback = "Wiki evidence is unavailable or needs rebuilding; use search_knowledge/read_document to check the original sources."

// WikiEvidenceOptions separates source-verified assistance from ordinary Wiki
// authoring. Existing Wiki agents may read manually maintained pages; a
// read-only knowledge assistant must only consume verified source derivatives.
// This is a server-side construction option, never a model tool argument.
type WikiEvidenceOptions struct {
	RequireFreshEvidence bool
}

func wikiEvidenceDescription(description string, options []WikiEvidenceOptions) string {
	if len(options) > 0 && options[0].RequireFreshEvidence {
		return description + "\nOnly published pages with matching original-source snapshots are available. " + wikiEvidenceFallback
	}
	return description
}

type wikiSourceFingerprinter interface {
	WikiSourceFingerprint(context.Context, uint64, string, string, string) (string, error)
}

type wikiEvidenceResult struct {
	fingerprint string
	err         error
}

// One checker per tool invocation bounds source work and avoids repeatedly
// loading the same document for every page/neighbor. It is never reused across
// calls: revocation, deletion and content changes must take effect next time.
type wikiEvidenceChecker struct {
	knowledge     interfaces.KnowledgeService
	fingerprinter wikiSourceFingerprinter
	sources       map[string]wikiEvidenceResult
}

func newWikiEvidenceChecker(wiki interfaces.WikiPageService, knowledge interfaces.KnowledgeService) *wikiEvidenceChecker {
	fingerprinter, _ := wiki.(wikiSourceFingerprinter)
	return &wikiEvidenceChecker{knowledge: knowledge, fingerprinter: fingerprinter, sources: map[string]wikiEvidenceResult{}}
}

func (c *wikiEvidenceChecker) currentIfRequired(ctx context.Context, page *types.WikiPage, required bool) (bool, error) {
	if !required {
		return true, nil
	}
	return c.current(ctx, page)
}

func (c *wikiEvidenceChecker) current(ctx context.Context, page *types.WikiPage) (bool, error) {
	if page == nil || page.Status != types.WikiPageStatusPublished || c.knowledge == nil || c.fingerprinter == nil {
		return false, nil
	}
	ids := page.SourceKnowledgeIDs()
	expected := types.WikiSourceFingerprints(page.PageMetadata)
	// Exact key equality also covers the delete/retract window: removing a
	// source_ref does not make the old body (which still includes it) safe.
	if len(ids) == 0 || len(ids) != len(expected) || len(ids) > wikiEvidenceMaxSourcesPerCall {
		return false, nil
	}
	for _, id := range ids {
		if expected[id] == "" {
			return false, nil
		}
		key := fmt.Sprintf("%d/%s/%s", page.TenantID, page.KnowledgeBaseID, id)
		result, ok := c.sources[key]
		if !ok {
			if len(c.sources) >= wikiEvidenceMaxSourcesPerCall {
				return false, nil
			}
			knowledge, err := c.knowledge.GetKnowledgeByIDOnly(ctx, id)
			result.err = err
			if err == nil && knowledge != nil && !knowledge.DeletedAt.Valid && knowledge.TenantID == page.TenantID &&
				knowledge.KnowledgeBaseID == page.KnowledgeBaseID && knowledge.ParseStatus == types.ParseStatusCompleted &&
				knowledge.EnableStatus == "enabled" {
				result.fingerprint, result.err = c.fingerprinter.WikiSourceFingerprint(ctx, page.TenantID, page.KnowledgeBaseID, id, knowledge.FileHash)
			}
			c.sources[key] = result
		}
		if result.err != nil {
			return false, result.err
		}
		if result.fingerprint == "" || result.fingerprint != expected[id] {
			return false, nil
		}
	}
	return true, nil
}
