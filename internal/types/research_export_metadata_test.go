package types

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestResearchExportDownloadMetadata(t *testing.T) {
	cases := []struct {
		name, options, mode, scope, folder string
	}{
		{"selected originals", `{"mode":"originals","scope":"selected","ids":["private-request-id"]}`, "originals", "selected", ""},
		{"nested folder", `{"mode":"agent","scope":"folder","folder_path":"项目/子目录"}`, "agent", "folder", "项目/子目录"},
		{"whole library", `{"mode":"agent","scope":"all"}`, "agent", "all", ""},
		{"legacy archive", "", "agent", "all", ""},
		{"corrupt options", `{broken`, "", "", ""},
		{"unknown options", `{"mode":"other","scope":"other"}`, "", "", ""},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			export := ResearchExport{ID: "export", Format: "zip", Status: "ready", AssetOptions: tc.options,
				FilePath: "private-storage-path", SourceIDs: StringArray{"private-source-a", "private-source-b"}, PageIDs: StringArray{"private-page-id"}}
			raw, err := json.Marshal(export)
			if err != nil {
				t.Fatal(err)
			}
			var response struct {
				ID       string                     `json:"id"`
				Status   string                     `json:"status"`
				Download *KnowledgeDownloadMetadata `json:"download"`
			}
			if err := json.Unmarshal(raw, &response); err != nil {
				t.Fatal(err)
			}
			if response.ID != "export" || response.Status != "ready" || response.Download == nil {
				t.Fatalf("missing export fields: %s", raw)
			}
			want := KnowledgeDownloadMetadata{Mode: tc.mode, Scope: tc.scope, FolderPath: tc.folder, DocumentCount: 2, ResearchDraftCount: 1}
			if *response.Download != want {
				t.Fatalf("metadata = %+v, want %+v", response.Download, want)
			}
			if strings.Contains(string(raw), "private-") || strings.Contains(string(raw), "asset_options") {
				t.Fatalf("internal identifiers or paths exposed: %s", raw)
			}
		})
	}
}

func TestResearchExportDraftOmitsDownloadMetadata(t *testing.T) {
	raw, err := json.Marshal(ResearchExport{Format: "pdf", PageID: "draft", SourceIDs: StringArray{"source"}})
	if err != nil {
		t.Fatal(err)
	}
	var response map[string]any
	if err := json.Unmarshal(raw, &response); err != nil {
		t.Fatal(err)
	}
	if _, exists := response["download"]; exists {
		t.Fatalf("draft export should not describe an asset package: %s", raw)
	}
	if response["page_id"] != "draft" || response["format"] != "pdf" {
		t.Fatalf("draft export fields changed: %s", raw)
	}
}

func TestResearchExportMissingMembershipOmitsCount(t *testing.T) {
	raw, err := json.Marshal(ResearchExport{Format: "zip", AssetOptions: `{"mode":"agent","scope":"selected","ids":["requested-id"]}`})
	if err != nil {
		t.Fatal(err)
	}
	var response struct {
		Download map[string]any `json:"download"`
	}
	if err := json.Unmarshal(raw, &response); err != nil {
		t.Fatal(err)
	}
	if _, exists := response.Download["document_count"]; exists {
		t.Fatalf("missing membership must not be reported as zero files or counted from request IDs: %s", raw)
	}
}
