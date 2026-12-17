ALTER TABLE dividend_snapshot
    DROP INDEX dividend_snapshot_content,
    ADD INDEX dividend_snapshot_source (disclosure_id, source_sha256);
