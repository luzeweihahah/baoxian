-- 规则接入人工审批记录（Phase 2）
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `rule_review` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `product_id` bigint unsigned NOT NULL,
  `rule_key` varchar(128) NOT NULL,
  `stage` varchar(32) NOT NULL,
  `decision` varchar(16) NOT NULL,
  `reviewer` varchar(128) DEFAULT NULL,
  `notes` text,
  `artifact_sha256` char(64) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `rule_review_product_idx` (`product_id`,`rule_key`,`created_at`),
  CONSTRAINT `rule_review_product_fk` FOREIGN KEY (`product_id`) REFERENCES `product` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
