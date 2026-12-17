-- Current empty database schema. Applied only on first MySQL initialization.
SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

CREATE TABLE `company` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `name` varchar(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin NOT NULL,
  `official_site_url` varchar(1024) DEFAULT NULL,
  `notes` text,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `document_entry_url` varchar(1024) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `company_name_unique` (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `document` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `sha256` varchar(64) NOT NULL,
  `filename` varchar(512) DEFAULT NULL,
  `mime_type` varchar(128) NOT NULL,
  `size` int NOT NULL,
  `storage_key` varchar(512) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `source_url` varchar(1024) DEFAULT NULL,
  `download_url` varchar(1024) DEFAULT NULL,
  `page_title` varchar(512) DEFAULT NULL,
  `product_id` bigint unsigned DEFAULT NULL,
  `type` varchar(32) DEFAULT NULL,
  `link_status` varchar(16) NOT NULL DEFAULT 'current',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `document_product_type_hash_unique` (`product_id`,`type`,`sha256`),
  CONSTRAINT `document_product_id_product_id_fk` FOREIGN KEY (`product_id`) REFERENCES `product` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `product` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `company_id` bigint unsigned NOT NULL,
  `name` varchar(255) NOT NULL,
  `normalized_name` varchar(255) NOT NULL,
  `identity_group` varchar(16) NOT NULL DEFAULT 'individual',
  `same_name_count` int unsigned NOT NULL DEFAULT '1',
  `sales_status` varchar(16) NOT NULL,
  `sales_status_raw` varchar(64) DEFAULT NULL,
  `status_fetched_at` datetime NOT NULL,
  `source_url` varchar(1024) NOT NULL,
  `category_code` varchar(64) NOT NULL,
  `category_name` varchar(255) NOT NULL,
  `association_record_id` varchar(128) COLLATE utf8mb4_0900_bin DEFAULT NULL,
  `official_product_code` varchar(128) DEFAULT NULL,
  `filing_number` varchar(128) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `official_product_url` varchar(1024) DEFAULT NULL,
  `confirmed_name` varchar(255) DEFAULT NULL,
  `confirmed_sales_status` varchar(16) DEFAULT NULL,
  `correction_note` text,
  `confirmed_at` datetime DEFAULT NULL,
  `confirmed_by` varchar(64) DEFAULT NULL,
  `previous_sales_status_raw` varchar(64) DEFAULT NULL,
  `integration_status` varchar(32) NOT NULL DEFAULT 'not_started',
  `integration_status_reason` text,
  `integration_last_task_id` bigint unsigned DEFAULT NULL,
  `integration_status_updated_at` datetime DEFAULT NULL,
  `sale_date_raw` varchar(255) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `product_company_name_idx` (`company_id`,`normalized_name`),
  KEY `product_sales_status_idx` (`sales_status`),
  KEY `product_company_record_idx` (`company_id`,`association_record_id`),
  CONSTRAINT `product_company_id_company_id_fk` FOREIGN KEY (`company_id`) REFERENCES `company` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `product_index_record` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `company_id` bigint unsigned NOT NULL,
  `product_id` bigint unsigned NOT NULL,
  `source_key` varchar(160) COLLATE utf8mb4_0900_bin NOT NULL,
  `association_record_id` varchar(128) COLLATE utf8mb4_0900_bin DEFAULT NULL,
  `name` varchar(255) NOT NULL,
  `normalized_name` varchar(255) NOT NULL,
  `sales_status` varchar(16) NOT NULL,
  `sales_status_raw` varchar(64) DEFAULT NULL,
  `sale_date_raw` varchar(255) DEFAULT NULL,
  `status_fetched_at` datetime NOT NULL,
  `source_url` varchar(1024) NOT NULL,
  `category_code` varchar(64) NOT NULL,
  `category_name` varchar(255) NOT NULL,
  `official_product_code` varchar(128) DEFAULT NULL,
  `filing_number` varchar(128) DEFAULT NULL,
  `detail_evidence` json DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `product_index_source_unique` (`source_key`),
  KEY `product_index_product_idx` (`product_id`),
  KEY `product_index_name_idx` (`company_id`,`normalized_name`),
  CONSTRAINT `product_index_company_fk` FOREIGN KEY (`company_id`) REFERENCES `company` (`id`),
  CONSTRAINT `product_index_product_fk` FOREIGN KEY (`product_id`) REFERENCES `product` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS product_formula (
  id bigint unsigned NOT NULL AUTO_INCREMENT,
  product_id bigint unsigned NOT NULL,
  document_id bigint unsigned NOT NULL,
  topic varchar(255) NOT NULL,
  title varchar(255) NOT NULL,
  source_text text NOT NULL,
  definition json NOT NULL,
  evidence json NOT NULL,
  source_position json NOT NULL,
  source_key binary(32) NOT NULL,
  scope_key binary(32) NOT NULL,
  complete_read boolean NOT NULL,
  review_status varchar(32) NOT NULL,
  created_at datetime(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at datetime(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  UNIQUE KEY product_formula_source_unique (product_id,document_id,source_key),
  KEY product_formula_topic_idx (product_id,topic),
  CONSTRAINT product_formula_product_fk FOREIGN KEY (product_id) REFERENCES product (id),
  CONSTRAINT product_formula_document_fk FOREIGN KEY (document_id) REFERENCES document (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

SET FOREIGN_KEY_CHECKS = 1;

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

-- Final dividend schema after 004 and 005.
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
    KEY dividend_snapshot_source (disclosure_id, source_sha256),
    CONSTRAINT dividend_snapshot_disclosure_fk FOREIGN KEY (disclosure_id) REFERENCES dividend_disclosure (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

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
