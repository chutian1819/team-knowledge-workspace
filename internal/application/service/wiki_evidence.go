package service

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"sort"
	"strings"

	"github.com/Tencent/WeKnora/internal/searchutil"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
)

const wikiEvidenceMaxBytes = 4 << 20
const wikiEvidenceMaxChunks = 10000

type wikiEvidenceWriteKey struct{}

type boundedWikiEvidenceChunks interface {
	ListWikiEvidenceChunks(context.Context, uint64, string, string, int) ([]*types.Chunk, error)
}

// Only the ingest pipeline can certify a body against the source material it
// actually read. Ordinary edits remain supported, but are not auto-certified.
func withWikiEvidenceWrite(ctx context.Context) context.Context {
	return context.WithValue(ctx, wikiEvidenceWriteKey{}, true)
}

func protectWikiEvidenceMetadata(ctx context.Context, page, existing *types.WikiPage) {
	if ctx.Value(wikiEvidenceWriteKey{}) == true {
		return
	}
	var keep map[string]string
	if existing != nil && page.Content == existing.Content && page.Summary == existing.Summary &&
		page.Title == existing.Title && page.PageType == existing.PageType {
		// Metadata-only changes may retain the old snapshot, never promote a
		// caller-supplied one. Changed source_refs will fail the exact-set check.
		keep = types.WikiSourceFingerprints(existing.PageMetadata)
	}
	page.PageMetadata = types.WithWikiSourceFingerprints(page.PageMetadata, keep)
}

// wikiSourceMaterial reads once: both the hash and model input use this exact
// set of original text/OCR/caption blocks. Derived summaries, questions, Wiki
// chunks and vector/index bookkeeping never become a new evidence source.
func wikiSourceMaterial(ctx context.Context, repo interfaces.ChunkRepository, tenantID uint64, kbID, knowledgeID string) ([]*types.Chunk, string, string, error) {
	if repo == nil {
		return nil, "", "", fmt.Errorf("Wiki source verification is unavailable")
	}
	var all []*types.Chunk
	var err error
	if bounded, ok := repo.(boundedWikiEvidenceChunks); ok {
		all, err = bounded.ListWikiEvidenceChunks(ctx, tenantID, kbID, knowledgeID, wikiEvidenceMaxChunks+1)
	} else {
		all, err = repo.ListAllChunksByKnowledgeID(ctx, tenantID, knowledgeID)
	}
	if err != nil {
		return nil, "", "", err
	}
	if len(all) > wikiEvidenceMaxChunks {
		return nil, "", "", fmt.Errorf("Wiki source exceeds verification chunk budget")
	}
	var textChunks []*types.Chunk
	parents := map[string]bool{}
	totalBytes := 0
	for _, chunk := range all {
		if chunk == nil || chunk.DeletedAt.Valid || !chunk.IsEnabled {
			continue
		}
		if chunk.TenantID != tenantID || chunk.KnowledgeID != knowledgeID || chunk.KnowledgeBaseID != kbID {
			return nil, "", "", fmt.Errorf("Wiki source chunk is outside its knowledge base")
		}
		if chunk.ChunkType == types.ChunkTypeText || chunk.ChunkType == "" {
			totalBytes += len(chunk.Content)
			if totalBytes > wikiEvidenceMaxBytes {
				return nil, "", "", fmt.Errorf("Wiki source exceeds verification byte budget")
			}
			textChunks = append(textChunks, chunk)
			parents[chunk.ID] = true
		}
	}
	sort.Slice(textChunks, func(i, j int) bool {
		if textChunks[i].ChunkIndex == textChunks[j].ChunkIndex {
			return textChunks[i].ID < textChunks[j].ID
		}
		return textChunks[i].ChunkIndex < textChunks[j].ChunkIndex
	})
	// Canonical source tuples bind the content to the source IDs and revisions.
	// Map order / query order cannot change the fingerprint.
	type block struct {
		ID, Kind, Parent, Content string
		Revision                  int
	}
	var blocks []block
	var body strings.Builder
	for _, chunk := range textChunks {
		blocks = append(blocks, block{chunk.ID, types.ChunkTypeText, "", chunk.Content, chunk.ContentRevision})
		body.WriteString(chunk.Content)
		body.WriteString("\n\n")
	}
	var children []*types.Chunk
	for _, chunk := range all {
		if chunk != nil && chunk.IsEnabled && !chunk.DeletedAt.Valid && parents[chunk.ParentChunkID] &&
			(chunk.ChunkType == types.ChunkTypeImageOCR || chunk.ChunkType == types.ChunkTypeImageCaption) {
			totalBytes += len(chunk.ImageInfo)
			if totalBytes > wikiEvidenceMaxBytes {
				return nil, "", "", fmt.Errorf("Wiki source exceeds verification byte budget")
			}
			children = append(children, chunk)
		}
	}
	sort.Slice(children, func(i, j int) bool { return children[i].ID < children[j].ID })
	imageByURL := map[string]types.ImageInfo{}
	for _, child := range children {
		var infos []types.ImageInfo
		if json.Unmarshal([]byte(child.ImageInfo), &infos) != nil {
			continue
		}
		for _, info := range infos {
			key := info.URL
			if key == "" {
				key = info.OriginalURL
			}
			if key == "" {
				continue
			}
			current := imageByURL[key]
			if current.URL == "" && current.OriginalURL == "" {
				current = info
			}
			if info.OCRText != "" {
				current.OCRText = info.OCRText
			}
			if info.Caption != "" {
				current.Caption = info.Caption
			}
			imageByURL[key] = current
		}
		// ImageInfo is the input actually rendered by the image enricher.
		blocks = append(blocks, block{child.ID, child.ChunkType, child.ParentChunkID, child.ImageInfo, child.ContentRevision})
	}
	keys := make([]string, 0, len(imageByURL))
	for key := range imageByURL {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	var images []types.ImageInfo
	for _, key := range keys {
		images = append(images, imageByURL[key])
	}
	rawImages, _ := json.Marshal(images)
	content := searchutil.EnrichContentWithImageInfo(strings.TrimSpace(body.String()), string(rawImages))
	raw, _ := json.Marshal(blocks)
	if len(raw) > wikiEvidenceMaxBytes || len(content) > wikiEvidenceMaxBytes {
		return nil, "", "", fmt.Errorf("Wiki source exceeds verification byte budget")
	}
	if len(textChunks) == 0 {
		return nil, "", "", nil
	}
	hash := sha256.Sum256(raw)
	return textChunks, content, hex.EncodeToString(hash[:]), nil
}

// WikiSourceFingerprint is an optional, read-only capability used by the Wiki
// agent tools. Source liveness, caller scope and per-call caching live there.
func (s *wikiPageService) WikiSourceFingerprint(ctx context.Context, tenantID uint64, kbID, knowledgeID, fileHash string) (string, error) {
	_, _, fingerprint, err := wikiSourceMaterial(ctx, s.chunkRepo, tenantID, kbID, knowledgeID)
	if fingerprint == "" {
		return "", err
	}
	return fileHash + "@" + fingerprint, err
}

func mergeWikiEvidence(page *types.WikiPage, additions, retracts []SlugUpdate) {
	fingerprints := types.WikiSourceFingerprints(page.PageMetadata)
	if fingerprints == nil {
		fingerprints = map[string]string{}
	}
	for _, update := range retracts {
		delete(fingerprints, update.KnowledgeID)
	}
	for _, update := range additions {
		if update.SourceFingerprint == "" {
			delete(fingerprints, update.KnowledgeID)
		} else {
			fingerprints[update.KnowledgeID] = update.SourceFingerprint
		}
	}
	page.PageMetadata = types.WithWikiSourceFingerprints(page.PageMetadata, fingerprints)
}
