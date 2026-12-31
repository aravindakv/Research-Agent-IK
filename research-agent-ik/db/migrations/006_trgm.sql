-- exact-identifier search leg (Jira keys, VSS paths, part numbers) uses a trigram index (Stage 3)
CREATE INDEX IF NOT EXISTS chunks_text_trgm ON vec.chunks USING gin (text gin_trgm_ops);