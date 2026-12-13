import hashlib
from importlib.util import find_spec
from io import BytesIO
import json
import unittest

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from baoxian_api.independent_audit.compare import check_frozen, compare
from baoxian_api.independent_audit.labels import facts, value


def original(open_top=False):
    writer = PdfWriter()

    def page(content):
        p = writer.add_blank_page(width=300, height=200)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                 NameObject('/Subtype'): NameObject('/Type1'),
                                 NameObject('/BaseFont'): NameObject('/Helvetica')})
        p[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(content.encode())
        p.replace_contents(stream)

    def row(y, *texts):
        return ''.join(f'BT /F1 9 Tf {x} {y} Td ({label}) Tj ET\n'
                       for x, label in zip([32, 116, 200], texts))

    page('''20 150 m 272 150 l 104 125 m 272 125 l 20 100 m 272 100 l
20 75 m 272 75 l 20 50 m 272 50 l
20 50 m 20 150 l 104 50 m 104 150 l 188 50 m 188 125 l 272 50 m 272 150 l S
''' + row(170, 'Case 1 Unit: CNY') + row(135, 'Year', 'Value')
         + row(109, '', 'Guaranteed', 'Bonus') + row(84, '1', '100', '100') + row(59, '2', '0', ''))
    if open_top:
        page('''26 125 m 278 125 l 26 100 m 278 100 l
26 100 m 26 150 l 110 100 m 110 150 l 194 100 m 194 150 l 278 100 m 278 150 l S
''' + row(135, '3', '52', '71') + row(110, '4', '53', '72'))
    else:
        page('''20 150 m 272 150 l 20 125 m 272 125 l
20 125 m 20 150 l 104 125 m 104 150 l 188 125 m 188 150 l 272 125 m 272 150 l S
''' + row(135, '3', '52', '71'))
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def candidate(data):
    paths = [['Year'], ['Value', 'Guaranteed'], ['Value', 'Bonus']]
    return dict(source_sha256=hashlib.sha256(data).hexdigest(), page_count=2, tables=[
        dict(page=1, table_id='a', bbox=[20, 50, 272, 150], row_count=4, column_count=3, header_rows=[0, 1],
             x_edges=[20, 104, 188, 272], y_edges=[50, 75, 100, 125, 150],
             grid=[[['Year', 2, 1], ['Value', 1, 2], -1], [-1, ['Guaranteed', 1, 1], ['Bonus', 1, 1]],
                   [['1', 1, 1], ['100', 1, 1], ['100', 1, 1]], [['2', 1, 1], ['0', 1, 1], None]],
             illustration_review=dict(column_header_paths=paths, row_axis=[[1], [2]],
                                      context=dict(scenario_lines=['Case 1'], units=['Unit: CNY']))),
        dict(page=2, table_id='b', continuation_of='a', row_count=1, column_count=3, header_rows=[],
             x_edges=[20, 104, 188, 272], y_edges=[50, 75],
             grid=[[['3', 1, 1], ['52', 1, 1], ['71', 1, 1]]],
             illustration_review=dict(column_header_paths=paths, row_axis=[[3]],
                                      inherited_context_from='a', inherited_unit_from='a'))])


class LabelTests(unittest.TestCase):
    def test_no_numeric_guess(self):
        self.assertEqual(value('09181.7 1')[0], 'unknown')
        self.assertNotEqual(value(''), value('0'))
        self.assertNotEqual(value('—'), value('0'))

    def test_context(self):
        self.assertEqual(facts(['案例一 李女士，35周岁，年交保费10,000元', '单位：万元']),
                         dict(case=['一'], age=['35'], sex=['女'], premium=['10000'], unit=['万元']))

    def test_multiline_case_number_does_not_merge_with_age(self):
        self.assertEqual(facts(['示例1', '40周岁，五年交，年交保费10万元']),
                         dict(case=['1'], age=['40'], payment_years=['五'], premium=['100000']))
        self.assertNotIn('case', facts(['投保示例：40周岁']))

    def test_roles_and_decimal(self):
        child = facts(['王先生为刚满百天的女儿小明选择年金保险，保至小明25周岁，年交保险费1.2万元'])
        self.assertEqual(child['premium'], ['12000'])
        self.assertEqual(child['age'], ['0'])
        self.assertEqual(child['sex'], ['女'])
        self.assertEqual(child['end_age'], ['25'])
        waived = facts(['年交保险费395元，豁免年交保险费10,000元'])
        self.assertEqual(waived, dict(premium=['395'], waived_premium=['10000']))

    def test_insured_ordinals_and_options_matter(self):
        people = '被保险人一：张先生 性别：男 投保年龄：45周岁 被保险人二：张太太 性别：女 投保年龄：45周岁'
        self.assertEqual(facts([people]), {'insured_一': ['男45'], 'insured_二': ['女45'], 'age': ['45']})
        self.assertNotEqual(facts(['基本保险责任和可选保险责任一']),
                            facts(['基本保险责任和可选保险责任二']))

    def test_policy_amount_and_event_provenance(self):
        text = ('投保举例 李先生（40周岁）为自己投保了甲公司护理保险，基本保险金额20万元，'
                '乙公司终身寿险（分红型）的基本保险金额为50万元。假如在80岁首次确诊疾病，给付保险金。')
        result = facts([text])
        self.assertEqual(result['age'], ['40'])
        self.assertEqual(result['event_ages'], ['疾病@80'])
        self.assertEqual(result['policy_amounts'], ['甲公司护理保险=200000|乙公司终身寿险(分红型)=500000'])
        swap = text.replace('20万元', 'X').replace('50万元', '20万元').replace('X', '50万元')
        self.assertNotEqual(result, facts([swap]))

    def test_unassigned_amounts_stay_ambiguous(self):
        self.assertEqual(facts(['基本保险金额20万元，基本保险金额50万元'])['insured'],
                         ['200000', '500000'])


@unittest.skipUnless(find_spec('cv2') and find_spec('numpy'), 'install independent-audit extra')
class IndependentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from baoxian_api.independent_audit.source import rebuild
        cls.data = original()
        cls.ref = rebuild(cls.data)

    def setUp(self):
        self.layout = candidate(self.data)
        self.first, self.tail = self.layout['tables']
        self.review = self.first['illustration_review']

    def detects(self, *expected):
        report = compare(self.ref, self.layout)
        self.assertEqual(report['status'], 'review')
        for name in expected:
            self.assertIn(name, report['issue_counts'])

    def test_control(self):
        report = compare(self.ref, self.layout)
        self.assertEqual(report['issues'], [])
        self.assertEqual(report['counts']['source_numbers'], 5)
        self.assertEqual(report['counts']['unique_key_and_position'], 6)

    def test_common_context_error_detected_from_first_premium(self):
        from copy import deepcopy
        ref = deepcopy(self.ref)
        for t in ref['tables']:
            t['paths'][1] = ['年度保险费']
            t['facts']['premium'] = ['1000']
        self.review['context']['scenario_lines'].append('年交保险费1000元')
        self.first['grid'][1][1][0] = '年度保险费'
        self.review['column_header_paths'][1] = ['value', '年度保险费']
        self.assertTrue(any(item[:2] == ['premium_conflict', 'pdf'] for item in compare(ref, self.layout)['issues']))

    def test_tail_repair_uses_original_pdf(self):
        from baoxian_api.independent_audit.repair import revise
        self.layout['tables'].pop()
        before = json.dumps(self.layout).encode()
        repaired = revise(self.data, before)
        self.assertEqual(len(self.layout['tables']), 1)
        self.assertEqual(len(repaired['tables']), 2)
        self.assertEqual(repaired['tables'][1]['grid'][0][1][0], '52')
        self.assertEqual(compare(self.ref, repaired)['status'], 'pass')
        with self.assertRaises(ValueError):
            revise(self.data+b' ', before)

    def test_missing_one_row_tail(self):
        self.layout['tables'].pop()
        self.detects('missing_or_ambiguous_region', 'missing_slot', 'missing_key')

    def test_open_top_and_shifted_margins(self):
        from baoxian_api.independent_audit.source import rebuild
        result = rebuild(original(open_top=True))
        self.assertEqual(result['issues'], [])
        first, tail = result['tables']
        self.assertEqual(tail['parent'], first['id'])
        self.assertEqual(tail['rows'], [['3', '52', '71'], ['4', '53', '72']])

    def test_gap_needs_clean_margins_and_second_axis(self):
        from baoxian_api.independent_audit.source import _edge_gap
        previous = dict(rows=[['20', '60', '400']], trailing=['第 2 页'])
        headings = [['年度'], ['年龄'], ['保费']]
        rows = [['30', '70', '800']]
        self.assertTrue(_edge_gap(previous, [], rows, headings))
        self.assertFalse(_edge_gap(previous, ['21 61 450'], rows, headings))
        self.assertFalse(_edge_gap(previous, [], [['30', '68', '800']], headings))
        self.assertFalse(_edge_gap(previous, [], rows, [['年度'], ['保费'], ['保额']]))

    def test_swapped_even_if_values_equal_and_declaration_agrees(self):
        self.first['grid'][1][1:] = self.first['grid'][1][:0:-1]
        self.review['column_header_paths'][1:] = self.review['column_header_paths'][:0:-1]
        self.detects('wrong_binding', 'relocated_key')

    def test_wrong_unit(self):
        self.review['context']['units'] = ['Unit: USD']
        self.detects('facts', 'missing_key', 'extra_key')

    def test_unknown_unit_cannot_hide_behind_verified_unit(self):
        self.review['context']['units'] = ['单位：未知']
        self.review['verified_context'] = {'unit': 'CNY'}
        self.detects('unknown_unit_declaration')

    def test_mislabeled_header_only(self):
        self.review['column_header_paths'][1][1] = 'Bonus'
        self.detects('header_declaration', 'duplicate_key')

    def test_dropped_role(self):
        del self.first['illustration_review']
        self.detects('unclassified_year_table', 'missing_key')

    def test_wrong_case(self):
        self.review['context']['scenario_lines'] = ['Case 2']
        self.detects('wrong_binding', 'missing_key', 'extra_key')

    def test_duplicate(self):
        self.tail['grid'][0][0][0] = '1'
        self.tail['illustration_review']['row_axis'] = [[1]]
        self.detects('duplicate_key')

    def test_blank(self):
        self.first['grid'][-1][-1] = ['0', 1, 1]
        self.detects('value')

    def test_amount(self):
        self.tail['grid'][0][1][0] = '53'
        self.detects('value')

    def test_shift(self):
        self.tail['x_edges'][1] += 8
        self.detects('boundaries')

    def test_cross_case(self):
        self.tail['continuation_of'] = 'unknown'
        self.detects('continuation')

    def test_bad_input(self):
        self.layout['source_sha256'] = 'bad'
        self.detects('scope_or_source')
        with self.assertRaises(ValueError):
            check_frozen(json.dumps(self.ref).encode(), 'bad', b'{}')

    def test_no_vacuous_pass(self):
        from baoxian_api.independent_audit.source import rebuild
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        buf = BytesIO()
        writer.write(buf)
        ref = rebuild(buf.getvalue())
        report = compare(ref, dict(page_count=1, source_sha256=ref['source_sha256'], tables=[]))
        self.assertEqual(report['status'], 'review')
        self.assertIn('no_independent_table', report['issue_counts'])
