"""Native matrix fixtures generated from controlled, source-backed layouts."""

from baoxian_api.agent_runtime.numeric_tables import normalize_layout


def rate_result(rows, *, measure=None):
    """rows are (conditions, printed rate) pairs, each with a distinct source row."""
    measure = measure or dict(unit='CNY', denominator='sum_assured', quantity='annual_premium', basis=10)
    layout = dict(schema='mapping-input-v1', source_sha256='a' * 64, document_version_id='fixture',
                  document_type='premium_rate', pages=[dict(page=1, width=100, height=100)], contexts=[],
                  tables=[dict(table_id='rate', page=1, row_count=len(rows), column_count=1,
                               grid=[[[value, 1, 1]] for _, value in rows])])
    segments = [dict(id=f'rate-{index}', conditions=conditions, measure=measure, not_applicable=['—'], regions=[
        dict(table_id='rate', mode='enumerated', rows=[index, index + 1], columns=[0, 1])])
        for index, (conditions, _) in enumerate(rows)]
    return normalize_layout(layout, revision_id='b' * 64, segments=segments)
