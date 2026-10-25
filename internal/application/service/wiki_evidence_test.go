package service

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/stretchr/testify/require"
)

type wikiEvidenceChunkRepo struct {
	interfaces.ChunkRepository
	chunks []*types.Chunk
	err    error
}

func (r *wikiEvidenceChunkRepo) ListAllChunksByKnowledgeID(context.Context, uint64, string) ([]*types.Chunk, error) {
	return r.chunks, r.err
}

func evidenceChunk(id, kind, text string) *types.Chunk {
	return &types.Chunk{ID: id, TenantID: 1, KnowledgeID: "doc", KnowledgeBaseID: "kb", IsEnabled: true, ChunkType: kind, Content: text}
}

func TestWikiEvidenceUsesTheSameOriginalBlocksForMapAndVerification(t *testing.T) {
	text := evidenceChunk("text", types.ChunkTypeText, "Evidence ![scan](resource://scan)")
	ocr := evidenceChunk("ocr", types.ChunkTypeImageOCR, "recognized")
	ocr.ParentChunkID = text.ID
	ocr.ImageInfo = `[{"url":"resource://scan","ocr_text":"recognized"}]`
	caption := evidenceChunk("caption", types.ChunkTypeImageCaption, "caption")
	caption.ParentChunkID = text.ID
	caption.ImageInfo = `[{"url":"resource://scan","caption":"diagram"}]`
	derived := evidenceChunk("wiki", types.ChunkTypeWikiPage, "must not become evidence")
	summary := evidenceChunk("summary", types.ChunkTypeSummary, "generated summary")
	repo := &wikiEvidenceChunkRepo{chunks: []*types.Chunk{text, ocr, caption, derived, summary}}
	ctx := context.Background()
	chunks, content, fingerprint, err := wikiSourceMaterial(ctx, repo, 1, "kb", "doc")
	require.NoError(t, err)
	require.Len(t, chunks, 1)
	require.Contains(t, content, "recognized")
	require.Contains(t, content, "diagram")
	require.NotContains(t, content, "must not become evidence")
	svc := &wikiPageService{chunkRepo: repo}
	current, err := svc.WikiSourceFingerprint(ctx, 1, "kb", "doc", "")
	require.NoError(t, err)
	require.Equal(t, "@"+fingerprint, current)
	// Reordering store rows and changing only generated/index metadata is inert.
	repo.chunks = []*types.Chunk{summary, caption, ocr, text, derived}
	derived.Content = "new generated content"
	summary.Content = "new generated summary"
	text.IndexStatus = "processing"
	_, sameContent, current, err := wikiSourceMaterial(ctx, repo, 1, "kb", "doc")
	require.NoError(t, err)
	require.Equal(t, content, sameContent)
	require.Equal(t, fingerprint, current)
	// An OCR edit, disabling a source block, and a text edit each invalidate it.
	ocr.ImageInfo = `[{"url":"resource://scan","ocr_text":"changed"}]`
	current, err = svc.WikiSourceFingerprint(ctx, 1, "kb", "doc", "")
	require.NoError(t, err)
	require.NotEqual(t, fingerprint, current)
	ocr.IsEnabled = false
	_, disabledContent, _, err := wikiSourceMaterial(ctx, repo, 1, "kb", "doc")
	require.NoError(t, err)
	require.NotContains(t, disabledContent, "changed")
	text.Content = "modified original"
	current, err = svc.WikiSourceFingerprint(ctx, 1, "kb", "doc", "")
	require.NoError(t, err)
	require.NotEqual(t, fingerprint, current)
}

func TestWikiEvidenceFailsClosedOnStorageScopeAndBudget(t *testing.T) {
	ctx := context.Background()
	repo := &wikiEvidenceChunkRepo{err: errors.New("unavailable")}
	_, _, _, err := wikiSourceMaterial(ctx, repo, 1, "kb", "doc")
	require.Error(t, err)
	repo.err = nil
	chunk := evidenceChunk("text", types.ChunkTypeText, "evidence")
	chunk.KnowledgeBaseID = "different"
	repo.chunks = []*types.Chunk{chunk}
	_, _, _, err = wikiSourceMaterial(ctx, repo, 1, "kb", "doc")
	require.ErrorContains(t, err, "outside")
	chunk.KnowledgeBaseID = "kb"
	chunk.Content = strings.Repeat("x", wikiEvidenceMaxBytes+1)
	_, _, _, err = wikiSourceMaterial(ctx, repo, 1, "kb", "doc")
	require.ErrorContains(t, err, "budget")
}

func TestWikiEvidenceMergeNeverRecertifiesUnchangedOldSources(t *testing.T) {
	page := &types.WikiPage{PageMetadata: types.WithWikiSourceFingerprints(types.JSON(`{"user_tag":"keep"}`), map[string]string{"old": "old-fingerprint", "removed": "removed-fingerprint"})}
	mergeWikiEvidence(page, []SlugUpdate{{KnowledgeID: "new", SourceFingerprint: "map-time-fingerprint"}}, []SlugUpdate{{KnowledgeID: "removed"}})
	require.Equal(t, map[string]string{"old": "old-fingerprint", "new": "map-time-fingerprint"}, types.WikiSourceFingerprints(page.PageMetadata))
	require.Contains(t, string(page.PageMetadata), "keep")
	mergeWikiEvidence(page, []SlugUpdate{{KnowledgeID: "old"}}, nil)
	require.NotContains(t, types.WikiSourceFingerprints(page.PageMetadata), "old", "missing map snapshot must not certify a newer body")
}

func TestWikiEvidenceMetadataCannotBePromotedByManualEdits(t *testing.T) {
	ctx := context.Background()
	stored := &types.WikiPage{Content: "old body", PageMetadata: types.WithWikiSourceFingerprints(nil, map[string]string{"doc": "old"})}
	page := &types.WikiPage{Content: "old body", PageMetadata: types.WithWikiSourceFingerprints(types.JSON(`{"other":true}`), map[string]string{"doc": "forged"})}
	protectWikiEvidenceMetadata(ctx, page, stored)
	require.Equal(t, "old", types.WikiSourceFingerprints(page.PageMetadata)["doc"])
	page.Content = "human replacement is still allowed"
	protectWikiEvidenceMetadata(ctx, page, stored)
	require.Empty(t, types.WikiSourceFingerprints(page.PageMetadata))
	require.Contains(t, string(page.PageMetadata), "other")
	page.PageMetadata = types.WithWikiSourceFingerprints(nil, map[string]string{"doc": "forged"})
	protectWikiEvidenceMetadata(ctx, page, nil)
	require.Empty(t, types.WikiSourceFingerprints(page.PageMetadata))
	page.PageMetadata = types.WithWikiSourceFingerprints(nil, map[string]string{"doc": "map-time"})
	protectWikiEvidenceMetadata(withWikiEvidenceWrite(ctx), page, stored)
	require.Equal(t, "map-time", types.WikiSourceFingerprints(page.PageMetadata)["doc"])
}

func TestWikiSummaryReducePersistsMapSnapshotAndManualEditInvalidatesIt(t *testing.T) {
	ctx, harness, _ := newWikiRevisionTestService(t)
	ingest := &wikiIngestService{wikiService: harness.svc, knowledgeSvc: liveKnowledgeStub{}}
	changed, _, _, deferred, err := ingest.reduceSlugUpdates(ctx, nil, "kb", "summary/source", []SlugUpdate{{
		Slug: "summary/source", Type: "summary", KnowledgeID: "k-row-guard", SourceRef: "k-row-guard",
		SourceFingerprint: "file-at-map-time@chunks-at-map-time", SummaryBody: "Original source summary", SummaryLine: "Source summary",
	}}, 1, &WikiBatchContext{}, nil)
	require.NoError(t, err)
	require.True(t, changed)
	require.False(t, deferred)
	page, err := harness.svc.GetPageBySlug(ctx, "kb", "summary/source")
	require.NoError(t, err)
	require.Equal(t, "file-at-map-time@chunks-at-map-time", types.WikiSourceFingerprints(page.PageMetadata)["k-row-guard"])
	// Generic Wiki editing still works; edited prose no longer claims to be
	// the untouched output verified against the pipeline's source snapshot.
	page.Content = "Human edited this summary"
	updated, err := harness.svc.UpdatePage(ctx, page)
	require.NoError(t, err)
	require.Equal(t, page.Content, updated.Content)
	require.Empty(t, types.WikiSourceFingerprints(updated.PageMetadata))
	readBack, err := harness.svc.GetPageBySlug(ctx, "kb", "summary/source")
	require.NoError(t, err)
	require.Equal(t, page.Content, readBack.Content)
}
