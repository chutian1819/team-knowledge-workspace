ALTER TABLE kb_shares ADD COLUMN allow_download BOOLEAN NOT NULL DEFAULT FALSE;
UPDATE kb_shares SET allow_download = TRUE WHERE permission IN ('editor', 'admin');
ALTER TABLE research_exports ADD COLUMN asset_options TEXT NOT NULL DEFAULT '';
