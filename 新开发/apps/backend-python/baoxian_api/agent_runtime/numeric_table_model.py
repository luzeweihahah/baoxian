"""Build the portable numeric-table-v1 result from resolved PDF bindings."""


def build_numeric_table(layout, base_version_id, version_id, segments, observations, unresolved):
    """Keep the source inventory separate from accepted business scopes."""
    regions = [region for segment in segments for region in segment["regions"]]
    context_ids = {
        reference["context_id"]
        for scope in [*segments, *regions, *unresolved]
        for reference in scope["evidence"]
        if "context_id" in reference
    }
    physical_tables = [
        {
            key: table[key] for key in (
                "table_id", "page", "bbox", "row_count", "column_count", "structure_status",
                "continuation_of", "continuation_status", "continuation_candidates",
            ) if key in table
        }
        for table in layout["tables"]
    ]
    contexts = [
        {key: context[key] for key in ("context_id", "page", "bbox", "text") if key in context}
        for context in layout["contexts"] if context["context_id"] in context_ids
    ]
    return {
        "schema": "numeric-table-v1",
        "source_sha256": layout["source_sha256"],
        "document_type": layout.get("document_type"),
        "document_version_id": layout.get("document_version_id"),
        "base_version_id": base_version_id,
        "version_id": version_id,
        "status": "partial" if unresolved else "complete",
        "physical_tables": physical_tables,
        "contexts": contexts,
        "segments": segments,
        "observations": observations,
        "unresolved": unresolved,
    }
