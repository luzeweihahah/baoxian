-- Apply to an existing product database. Safe to run again.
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
