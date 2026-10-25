package types

import "encoding/json"

// KnowledgeDownloadMetadata describes the immutable membership and options of
// an export without exposing source IDs or internal storage paths.
type KnowledgeDownloadMetadata struct {
	Mode               string `json:"mode"`
	Scope              string `json:"scope"`
	FolderPath         string `json:"folder_path,omitempty"`
	DocumentCount      int    `json:"document_count,omitempty"`
	ResearchDraftCount int    `json:"research_draft_count"`
}

func (export ResearchExport) MarshalJSON() ([]byte, error) {
	type exportJSON ResearchExport
	var download *KnowledgeDownloadMetadata
	if export.Format == "zip" {
		// Exports created before explicit scopes were introduced used the
		// whole-library Agent archive. Keep those existing records readable.
		options := KnowledgeDownloadOptions{Mode: "agent", Scope: "all"}
		if export.AssetOptions != "" {
			if err := json.Unmarshal([]byte(export.AssetOptions), &options); err != nil {
				options = KnowledgeDownloadOptions{}
			}
		}
		download = &KnowledgeDownloadMetadata{
			DocumentCount: len(export.SourceIDs), ResearchDraftCount: len(export.PageIDs),
		}
		if options.Mode == "agent" || options.Mode == "originals" {
			download.Mode = options.Mode
		}
		switch options.Scope {
		case "all", "selected":
			download.Scope = options.Scope
		case "folder":
			download.Scope = options.Scope
			download.FolderPath = options.FolderPath
		}
	}
	return json.Marshal(struct {
		exportJSON
		Download *KnowledgeDownloadMetadata `json:"download,omitempty"`
	}{exportJSON: exportJSON(export), Download: download})
}
