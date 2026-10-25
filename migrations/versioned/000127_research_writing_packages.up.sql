CREATE TABLE research_writing_packages (
 id VARCHAR(36) PRIMARY KEY, tenant_id BIGINT NOT NULL,
 organization_id VARCHAR(36) NOT NULL, name VARCHAR(320) NOT NULL,
 description TEXT NOT NULL DEFAULT '',
 status VARCHAR(16) NOT NULL CHECK (status IN ('published', 'revoked')),
 version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
 provenance JSONB NOT NULL, request_hash VARCHAR(64) NOT NULL,
 reviewed_by VARCHAR(512) NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX research_writing_packages_owner ON research_writing_packages(tenant_id, created_at DESC);
CREATE INDEX research_writing_packages_org ON research_writing_packages(organization_id, status);
ALTER TABLE research_writing_rules ADD COLUMN package_id VARCHAR(36) NOT NULL DEFAULT '';
CREATE INDEX research_writing_rules_package ON research_writing_rules(package_id);
