-- 为已存在的 product_calculation 补充 rule_key（跨库定位用的自然键）
SET NAMES utf8mb4;

ALTER TABLE `product_calculation`
  ADD COLUMN `rule_key` varchar(128) NOT NULL DEFAULT '' AFTER `product_id`,
  ADD UNIQUE KEY `product_calculation_rule_key_unique` (`rule_key`);
