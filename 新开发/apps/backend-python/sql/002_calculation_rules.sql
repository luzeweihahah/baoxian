-- 产品计算规则：计算档案、公式、参数表
-- 说明：product 表已有产品编码与信息，这里只做计算规则扩展，不改动既有列。
-- 注意：本套表使用 calculation_ 前缀，避免与官方公式表 product_formula 同名冲突。
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `product_calculation` (
  `product_id` bigint unsigned NOT NULL,
  `rule_key` varchar(128) NOT NULL DEFAULT '',
  `version` int unsigned NOT NULL DEFAULT 1,
  `status` varchar(16) NOT NULL DEFAULT 'draft',
  `inputs` json NOT NULL,
  `constraints` json DEFAULT NULL,
  `verification` json DEFAULT NULL,
  `note` varchar(255) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`product_id`),
  UNIQUE KEY `product_calculation_rule_key_unique` (`rule_key`),
  CONSTRAINT `product_calculation_product_fk` FOREIGN KEY (`product_id`) REFERENCES `product` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `calculation_formula` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `product_id` bigint unsigned NOT NULL,
  `metric_code` varchar(64) NOT NULL,
  `title` varchar(128) NOT NULL,
  `unit` varchar(16) NOT NULL,
  `mode` varchar(32) NOT NULL,
  `expression` json NOT NULL,
  `version` int unsigned NOT NULL DEFAULT 1,
  `status` varchar(16) NOT NULL DEFAULT 'draft',
  `source_document_id` bigint unsigned DEFAULT NULL,
  `source_locator` varchar(255) DEFAULT NULL,
  `verification` json DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `calculation_formula_unique` (`product_id`,`metric_code`,`version`),
  KEY `calculation_formula_product_idx` (`product_id`),
  CONSTRAINT `calculation_formula_product_fk` FOREIGN KEY (`product_id`) REFERENCES `product_calculation` (`product_id`) ON DELETE CASCADE,
  CONSTRAINT `calculation_formula_document_fk` FOREIGN KEY (`source_document_id`) REFERENCES `document` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `calculation_parameter_table` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `product_id` bigint unsigned NOT NULL,
  `table_code` varchar(64) NOT NULL,
  `axes` json NOT NULL,
  `value_column` varchar(32) NOT NULL DEFAULT 'value',
  `basis_amount` int unsigned NOT NULL DEFAULT 10000,
  `basis_kind` varchar(32) NOT NULL DEFAULT 'sum_assured',
  `unit` varchar(16) NOT NULL DEFAULT 'CNY',
  `storage_kind` varchar(16) NOT NULL DEFAULT 'csv',
  `storage_key` varchar(512) NOT NULL,
  `row_count` int unsigned NOT NULL DEFAULT 0,
  `content_sha256` varchar(64) DEFAULT NULL,
  `source_document_id` bigint unsigned DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `calculation_parameter_unique` (`product_id`,`table_code`),
  CONSTRAINT `calculation_parameter_product_fk` FOREIGN KEY (`product_id`) REFERENCES `product_calculation` (`product_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 参数表明细：逐格入库。axes 保存该行的维度取值，axis_hash 用于唯一键。
CREATE TABLE IF NOT EXISTS `calculation_parameter_value` (
  `product_id` bigint unsigned NOT NULL,
  `table_code` varchar(64) NOT NULL,
  `axis_hash` char(64) NOT NULL,
  `axes` json NOT NULL,
  `value` decimal(24,6) NOT NULL,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`product_id`,`table_code`,`axis_hash`),
  CONSTRAINT `calculation_parameter_value_fk` FOREIGN KEY (`product_id`,`table_code`)
    REFERENCES `calculation_parameter_table` (`product_id`,`table_code`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
