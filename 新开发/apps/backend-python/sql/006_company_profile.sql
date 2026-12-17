-- Product database migration for existing installations.
CREATE TABLE IF NOT EXISTS company_profile_fact (
  id bigint unsigned NOT NULL AUTO_INCREMENT,
  company_id bigint unsigned NOT NULL,
  kind varchar(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  identifier_namespace varchar(40) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL,
  identifier_code varchar(128) COLLATE utf8mb4_0900_bin DEFAULT NULL,
  revises_fact_id bigint unsigned DEFAULT NULL,
  fact_sha256 binary(32) NOT NULL,
  fact json NOT NULL,
  source json NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY company_profile_fact_identity (company_id, fact_sha256),
  KEY company_profile_identifier (identifier_namespace, identifier_code),
  KEY company_profile_revision (company_id, revises_fact_id),
  CONSTRAINT company_profile_fact_company_fk FOREIGN KEY (company_id) REFERENCES company (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
