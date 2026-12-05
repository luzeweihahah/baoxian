import unittest
from unittest.mock import patch

from baoxian_api.numeric_pdf import table_evidence
from baoxian_api.numeric_pdf.tables import make_table


class TableEvidenceIdentityTest(unittest.TestCase):
    def test_gap_recovery_preserves_distinct_original_table_ids(self):
        matrix = [1, 0, 0, 1, 0, 0]
        cells = [{'bbox': [0, 0, 10, 10], 'text': 'a'},
                 {'bbox': [10, 0, 20, 10], 'text': 'b'},
                 {'bbox': [0, 10, 10, 20], 'text': 'c'}]
        first = make_table([0, 0, 20, 20], cells, 1, matrix, 'key', 1, 'ruled')
        second = make_table([0, 0, 20, 20], cells, 1, matrix, 'key', 2, 'ruled')

        class Page:
            page_number = 1
            chars = []

            def extract_words(self, **kwargs):
                return []

        with patch.object(table_evidence, 'text_tolerances', return_value=(1, 1)), \
             patch.object(table_evidence, 'extract_text', return_value='recovered'):
            result = table_evidence.capture(Page(), [first, second], matrix, 'key')
        self.assertEqual([item['table_id'] for item in result], [first['table_id'], second['table_id']])
        self.assertEqual(len({cell['cell_id'] for item in result for cell in item['cells']}), 8)
        self.assertTrue(all(item['physical_recovery']['cells_added'] == 1 for item in result))
