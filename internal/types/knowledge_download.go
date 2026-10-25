package types

// KnowledgeDownloadOptions specifies the full server-side scope. Pagination
// and UI filters never silently narrow an entire-library or folder download.
type KnowledgeDownloadOptions struct {
	Scope      string   `json:"scope"`
	IDs        []string `json:"ids,omitempty"`
	FolderPath string   `json:"folder_path,omitempty"`
	Mode       string   `json:"mode"`
}
