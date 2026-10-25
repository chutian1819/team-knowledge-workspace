package types

import "time"

// A published package contains explicitly reviewed, detached writing guidance.
// Provenance is private audit data (IDs/versions only); it never grants source
// access and is never serialized in recipient responses or model prompts.
type ResearchWritingPackage struct {
	ID             string    `json:"id" gorm:"primaryKey;type:varchar(36)"`
	TenantID       uint64    `json:"-" gorm:"index"`
	OrganizationID string    `json:"organization_id" gorm:"index"`
	Name           string    `json:"name"`
	Description    string    `json:"description"`
	Status         string    `json:"status"`
	Version        int       `json:"version"`
	Provenance     JSON      `json:"-" gorm:"type:json"`
	RequestHash    string    `json:"-"`
	ReviewedBy     string    `json:"-"`
	CreatedAt      time.Time `json:"created_at"`
	UpdatedAt      time.Time `json:"updated_at"`
}
