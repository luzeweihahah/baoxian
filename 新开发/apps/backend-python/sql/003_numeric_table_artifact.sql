CREATE TABLE IF NOT EXISTS numeric_table_artifact (
  id bigint unsigned NOT NULL AUTO_INCREMENT,
  product_id bigint unsigned NOT NULL,
  document_id bigint unsigned NOT NULL,
  source_sha256 char(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  layout_version varchar(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  layout_sha256 char(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  layout_revision_id char(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  layout_key varchar(512) NOT NULL,
  payload_sha256 char(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  observation_count int unsigned NOT NULL,
  unresolved_count int unsigned NOT NULL,
  created_at datetime(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  UNIQUE KEY numeric_table_artifact_revision (product_id, document_id, layout_sha256, layout_revision_id, payload_sha256),
  CONSTRAINT numeric_table_artifact_product_fk FOREIGN KEY (product_id) REFERENCES product (id),
  CONSTRAINT numeric_table_artifact_document_fk FOREIGN KEY (document_id) REFERENCES document (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
