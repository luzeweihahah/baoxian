CREATE TABLE IF NOT EXISTS dividend_disclosure (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    company_id BIGINT UNSIGNED NOT NULL,
    query_name VARCHAR(255) COLLATE utf8mb4_0900_bin NOT NULL,
    current_snapshot_id BIGINT UNSIGNED DEFAULT NULL,
    UNIQUE KEY dividend_company_query (company_id, query_name),
    CONSTRAINT dividend_disclosure_company_fk FOREIGN KEY (company_id) REFERENCES company (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

CREATE TABLE IF NOT EXISTS dividend_snapshot (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    disclosure_id BIGINT UNSIGNED NOT NULL,
    version INT UNSIGNED NOT NULL,
    source_sha256 CHAR(64) CHARACTER SET ascii NOT NULL,
    source JSON NOT NULL,
    rows_json JSON NOT NULL,
    association JSON NOT NULL,
    captured_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY dividend_snapshot_version (disclosure_id, version),
    UNIQUE KEY dividend_snapshot_content (disclosure_id, source_sha256),
    CONSTRAINT dividend_snapshot_disclosure_fk FOREIGN KEY (disclosure_id) REFERENCES dividend_disclosure (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
