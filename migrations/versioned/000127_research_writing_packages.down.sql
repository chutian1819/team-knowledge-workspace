-- Only package-specific records are removed; original writing rules remain.
DELETE FROM research_writing_rules WHERE package_id <> '';
DROP INDEX research_writing_rules_package;
ALTER TABLE research_writing_rules DROP COLUMN package_id;
DROP TABLE research_writing_packages;
