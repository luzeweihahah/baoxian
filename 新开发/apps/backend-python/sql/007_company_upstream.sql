-- Apply to the product database. Existing source tables stay readable.
CREATE TABLE IF NOT EXISTS company_upstream_version (
  id bigint unsigned NOT NULL AUTO_INCREMENT,
  company_id bigint unsigned NOT NULL,
  identity_sha256 binary(32) NOT NULL,
  content_sha256 binary(32) NOT NULL,
  fetched_at datetime(6) NOT NULL,
  task_id bigint unsigned NOT NULL,
  observation json NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY company_upstream_content (company_id, identity_sha256, content_sha256),
  KEY company_upstream_task (company_id, task_id),
  CONSTRAINT company_upstream_company_fk FOREIGN KEY (company_id) REFERENCES company (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
