-- Apply to the product database. Adds immutable versioned insurance scripts and monotonic publish sequence.
CREATE TABLE IF NOT EXISTS insurance_script_publish_state (
  id tinyint unsigned NOT NULL PRIMARY KEY,
  publish_seq bigint unsigned NOT NULL DEFAULT 0,
  updated_at datetime(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO insurance_script_publish_state (id, publish_seq) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS insurance_script (
  id bigint unsigned NOT NULL AUTO_INCREMENT,
  script_code varchar(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  version int unsigned NOT NULL,
  content_digest char(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  status varchar(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'draft',
  is_current_published tinyint(1) NOT NULL DEFAULT 0,
  scenario varchar(48) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  product_category varchar(48) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'general',
  title varchar(200) NOT NULL,
  keywords json NOT NULL,
  summary varchar(500) NOT NULL,
  response_structure json NOT NULL,
  script_template text NOT NULL,
  slots json NOT NULL,
  compliance_warnings json NOT NULL,
  published_by varchar(120) DEFAULT NULL,
  published_at datetime(6) DEFAULT NULL,
  created_at datetime(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at datetime(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  UNIQUE KEY insurance_script_code_version (script_code, version),
  KEY insurance_script_published_lookup (is_current_published, scenario, product_category),
  KEY insurance_script_status_code (status, script_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
