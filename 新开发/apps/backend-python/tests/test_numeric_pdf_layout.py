import hashlib
import re
from importlib.util import find_spec
from io import BytesIO
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from baoxian_api.app import create_app
from baoxian_api.documents import DocumentService


def pdf_with_content(content, width=300, height=200):
    writer = PdfWriter()
    page = writer.add_blank_page(width=width, height=height)
    font = DictionaryObject({
        NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'),
        NameObject('/BaseFont'): NameObject('/Helvetica'),
    })
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Font'): DictionaryObject({NameObject('/F1'): font}),
    })
    stream = DecodedStreamObject()
    stream.set_data(content)
    page.replace_contents(stream)
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


def table_pdf(overlay=b''):
    return pdf_with_content(b"""
        30 10 m 230 10 l 30 40 m 230 40 l 30 70 m 230 70 l 30 100 m 230 100 l
        30 10 m 30 100 l 130 10 m 130 70 l 230 10 m 230 100 l S
        BT /F1 12 Tf 40 115 Td (Numeric table) Tj ET
        BT /F1 12 Tf 45 80 Td (Amount) Tj ET
        BT /F1 12 Tf 45 50 Td (25) Tj ET
        BT /F1 12 Tf 145 50 Td (12.50) Tj ET
        BT /F1 12 Tf 45 20 Td (26) Tj ET
        BT /F1 12 Tf 145 20 Td (16.25) Tj ET
    """ + overlay)


def text_at(x, y, text):
    return f'BT /F1 8 Tf {x} {y} Td ({text}) Tj ET'


def positioned_rows(rows, *, columns, top=150, step=16):
    return '\n'.join(text_at(x, top - index * step, label)
                     for index, row in enumerate(rows) for x, label in zip(columns, row, strict=True))


def scanned_tables(*, mixed=False, count=1, grid=True, vector_grid=False):
    image = Image.new('RGB', (750, 500), 'white')
    if grid:
        draw = ImageDraw.Draw(image)
        for x in (75, 325, 575):
            draw.line((x, 200, x, 425), fill='black', width=3)
        for y in (200, 275, 350, 425):
            draw.line((75, y, 575, y), fill='black', width=3)
    raster = BytesIO()
    image.save(raster, format='PDF', resolution=180)
    source = PdfReader(raster).pages[0]
    writer = PdfWriter()
    commands = [text_at(35, 140, 'Native title')]
    if vector_grid:
        commands += [f'{x} 30 m {x} 120 l S' for x in (30, 130, 230)]
        commands += [f'30 {y} m 230 {y} l S' for y in (30, 60, 90, 120)]
        commands.append(text_at(42, 105, 'Year'))
    overlay = PdfReader(BytesIO(pdf_with_content('\n'.join(commands).encode()))).pages[0] if mixed else None
    for _ in range(count):
        page = writer.add_page(source)
        if overlay is not None:
            page.merge_page(overlay)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def table_predictions(heads, *, score=.99):
    predictions = []
    for row, head in enumerate(heads):
        for x, value in ((105, head), (360, '12.50')):
            y = 218 + 75 * row
            predictions.append(([[x, y], [x + 40, y], [x + 40, y + 17], [x, y + 17]], value, score))
    return predictions


class FixedOcr:
    evidence = {'name': 'test engine'}

    def __init__(self, *pages):
        self.pages = iter(pages)

    def __call__(self, image):
        return next(self.pages), []


class NumericPdfLayoutTests(unittest.TestCase):
    def setUp(self):
        self.body = table_pdf()
        self.auth = {'Authorization': 'Bearer test-token'}

        class Storage:
            async def get(_, key):
                if key != 'documents/test.pdf':
                    raise AssertionError(key)
                return {'body': self.body}

        self.service = DocumentService('mysql://localhost/product', 'mysql://localhost/crawl', Storage())

    def get_layout(self, kind, digest=None, mime_type='application/pdf'):
        row = dict(
            id=51, type=kind, mime_type=mime_type, sha256=digest or hashlib.sha256(self.body).hexdigest(),
            storage_key='documents/test.pdf',
        )
        with patch.object(self.service, '_query', return_value=[row]):
            with TestClient(create_app(internal_api_token='test-token', document_service=self.service)) as client:
                return client.get('/api/documents/51/layout', headers=self.auth)

    def test_existing_numeric_pdf_returns_compact_grid_with_merges(self):
        for kind, layout_type in [('rate_table', 'premium_rate'), ('cash_value_table', 'cash_value')]:
            with self.subTest(kind=kind):
                response = self.get_layout(kind)
                self.assertEqual(response.status_code, 200, response.text)
                layout = response.json()
                self.assertEqual(layout['schema'], 'mapping-input-v1')
                self.assertEqual(layout['document_type'], layout_type)
                self.assertEqual(layout['source_sha256'], hashlib.sha256(self.body).hexdigest())
                self.assertEqual(layout['tables'][0]['grid'], [
                    [['Amount', 1, 2], -1], [['25', 1, 1], ['12.50', 1, 1]],
                    [['26', 1, 1], ['16.25', 1, 1]],
                ])
                self.assertNotIn('cells', layout['tables'][0])
                self.assertIn('Numeric table', layout['contexts'][0]['text'])

    def test_compact_page_size_uses_the_same_rotated_space_as_its_grid(self):
        writer = PdfWriter()
        page = writer.add_page(PdfReader(BytesIO(table_pdf())).pages[0])
        page.rotate(90)
        output = BytesIO()
        writer.write(output)
        self.body = output.getvalue()
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result['pages'][0], {'page': 1, 'width': 200, 'height': 300, 'rotation': 90})
        self.assertTrue(result['tables'])
        self.assertGreater(result['tables'][0]['bbox'][3], 200)

    def test_unruled_enumerated_grid_keeps_categorical_columns(self):
        headers = ('Policy Term', 'Payment Term', 'Age', 'Sex', 'Year', 'Cash Value')
        rows = [('Lifetime', '3', '18', 'Male', str(year), '125.30') for year in range(1, 7)]
        self.body = pdf_with_content(positioned_rows([headers, *rows], columns=(20, 90, 160, 200, 235, 275)).encode(),
                                     width=360)
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        table, = response.json()['tables']
        self.assertEqual(table['column_count'], 6)
        self.assertEqual(table['header_rows'], [0])
        self.assertEqual([cell[0] for cell in table['grid'][-1]], list(rows[-1]))

    def test_ruled_age_matrix_reads_side_labels_and_keeps_first_continuation_row(self):
        def page(rows, top, side=None):
            edges = (155, 228, 261, 294)
            bottom = top - 14 * len(rows)
            rules = [f'{x} {bottom} m {x} {top} l S' for x in edges]
            rules += [f'{edges[0]} {y} m {edges[-1]} {y} l S' for y in range(bottom, top + 1, 14)]
            text = positioned_rows(rows, columns=(163, 235, 269), top=top-10, step=14)
            if side:
                text += '\n' + positioned_rows(side, columns=(54, 115), top=top-10, step=14)
            return PdfReader(BytesIO(pdf_with_content('\n'.join([*rules, text]).encode(), width=340))).pages[0]

        writer = PdfWriter()
        writer.add_page(page([('Policyyear/age','18','19'), ('1','10','11'), ('2','20','21')], 71,
                             [('Policy term','Lifetime'), ('Payment term','5'), ('Sex','Female')]))
        writer.add_page(page([('3','30','31'), ('4','40','41'), ('5','50','51')], 173))
        output = BytesIO()
        writer.write(output)
        self.body = output.getvalue()
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        first, second = response.json()['tables']
        self.assertEqual(first['section_scope']['term']['value'], 'Lifetime')
        self.assertEqual(first['section_scope']['payment']['value'], '5')
        self.assertEqual(second['section_scope']['sex']['value'], 'Female')
        self.assertEqual(second['section_scope']['sex']['page'], 1)
        self.assertEqual(second['continuation_of'], first['table_id'])
        self.assertEqual(second['header_rows'], [])
        self.assertEqual(second['grid'][0][1][0], '30')

    def test_linked_numeric_body_clears_inferred_header_only_with_year_progression(self):
        from baoxian_api.numeric_pdf.continuations import bind_continuations

        def table(page, labels):
            return {'table_id':str(page), 'page_number':page, 'native_bounding_box':[15, 15, 100, 70],
                    'row_count':len(labels), 'column_count':2, 'column_edges_native':[15, 45, 100],
                    'header_rows_candidate':[0],
                    'cells':[{'row_index':i, 'column_index':j, 'raw_text':value, 'header_candidate':i==0}
                             for i,label in enumerate(labels) for j,value in enumerate((label,'9.25'))]}

        pages = [{'page_number':1,'width':200}, {'page_number':2,'width':200}]
        for first, second, header_rows in [('4','5',[]), ('3','4',[0]), ('4','6',[0])]:
            with self.subTest(first=first,second=second):
                result = bind_continuations({'pages':pages,'tables':[table(1,['保单年度','2','3']),
                                                                      table(2,[first,second])]})
                parent, child = result['tables']
                self.assertEqual(child['continuation_of'], parent['table_id'])
                self.assertEqual(child['header_rows_candidate'], header_rows)
                self.assertEqual(child['cells'][0]['header_candidate'], bool(header_rows))

    def test_unruled_enumerated_columns_are_identified_after_reordering(self):
        order = (3, 1, 4, 0, 2, 5)
        labels = ('Policy Term', 'Payment Term', 'Age', 'Sex', 'Year', 'Cash Value')
        values = [('Lifetime', '3', '18', 'Male', str(year), '125.30') for year in range(1, 7)]
        rows = [tuple(row[i] for i in order) for row in (labels, *values)]
        self.body = pdf_with_content(positioned_rows(rows, columns=(20, 65, 135, 190, 250, 280)).encode(),
                                     width=365)
        response = self.get_layout('cash_value_table')
        table, = response.json()['tables']
        self.assertEqual(table['header_rows'], [0])
        self.assertEqual([cell[0] for cell in table['grid'][-1]], list(rows[-1]))

    def test_close_section_notes_belong_only_to_the_following_grid(self):
        columns = (22, 91, 145, 199)
        head = ('PolicyYear/Age', '40', '41', '42')
        content = '\n'.join([
            text_at(23, 184, 'PaymentTerm'), text_at(85, 184, '3'), text_at(23, 174, 'Male'),
            positioned_rows([head, ('1', '11.50', '12.50', '13.50')], columns=columns, top=162, step=10),
            text_at(23, 142, 'Female'),
            positioned_rows([head, ('1', '21.50', '22.50', '23.50')], columns=columns, top=132, step=10),
            text_at(23, 112, 'PaymentTerm'), text_at(85, 112, '5'), text_at(23, 102, 'Male'),
            positioned_rows([head, ('1', '31.50', '32.50', '33.50')], columns=columns, top=90, step=10),
        ])
        self.body = pdf_with_content(content.encode())
        layout = self.get_layout('cash_value_table').json()
        self.assertEqual([(t['section_scope']['payment']['value'], t['section_scope']['sex']['value'])
                          for t in layout['tables']], [('3','Male'),('3','Female'),('5','Male')])
        self.assertEqual(layout['tables'][1]['grid'][1][2][0], '22.50')
        context = {c['context_id']: c for c in layout['contexts']}
        child = layout['tables'][1]
        self.assertEqual({context[c]['text'] for c in child['context_ids']}, {'PaymentTerm 3', 'Female'})

    def test_split_condition_note_keeps_source_page_for_each_field(self):
        columns = (22, 91, 145, 199)
        head = ('PolicyYear/Age', '40', '41', '42')
        first = '\n'.join([
            text_at(23, 190, 'PaymentTerm'), text_at(85, 190, '3'), text_at(23, 179, 'Male'),
            positioned_rows([head, ('1', '11', '12', '13')], columns=columns, top=165, step=12),
            text_at(23, 12, 'PolicyTerm'), text_at(85, 12, 'Lifetime'),
        ])
        second = '\n'.join([
            text_at(23, 190, 'PaymentTerm'), text_at(85, 190, '5'), text_at(23, 179, 'Female'),
            positioned_rows([head, ('1', '21', '22', '23')], columns=columns, top=165, step=12),
        ])
        writer = PdfWriter()
        for content in (first, second):
            writer.add_page(PdfReader(BytesIO(pdf_with_content(content.encode()))).pages[0])
        output = BytesIO()
        writer.write(output)
        self.body = output.getvalue()
        _, table = self.get_layout('cash_value_table').json()['tables']
        self.assertEqual({k:(v['value'],v['page']) for k,v in table['section_scope'].items()},
                         {'term':('Lifetime',1),'payment':('5',2),'sex':('Female',2)})

    def test_explicit_age_subset_keeps_continuation_with_changed_width(self):
        first = '\n'.join([text_at(23, 190, 'PaymentTerm'), text_at(85, 190, '3'), text_at(23, 179, 'Male'),
                          positioned_rows([('PolicyYear/Age','40','41','42'), ('1','11','12','13')],
                                          columns=(22, 90, 150, 200), top=166, step=12)])
        second = positioned_rows([('PolicyYear/Age','40','42'), ('2','21','23')],
                                 columns=(22, 90, 230), top=185, step=12)
        writer = PdfWriter()
        for content in (first, second):
            writer.add_page(PdfReader(BytesIO(pdf_with_content(content.encode()))).pages[0])
        output = BytesIO()
        writer.write(output)
        self.body = output.getvalue()
        left,right = self.get_layout('cash_value_table').json()['tables']
        self.assertEqual(right['continuation_of'], left['table_id'])
        self.assertEqual(right['age_axis'], [40,42])
        self.assertEqual(right['grid'][1][2][0], '23')

    def test_explicit_year_headers_keep_columns_with_no_amounts(self):
        columns = (20, 85, 155, 200, *range(250, 650, 50))
        head = ('PolicyTerm', 'PaymentTerm', 'Age', 'Sex', *(f'{n}policyyear' for n in range(1, 9)))
        rows = [('Lifetime', '3', str(age), 'Male', '12.50', '13.50', '14.50', '', '', '', '', '')
                for age in range(18, 24)]
        self.body = pdf_with_content(positioned_rows([head, *rows], columns=columns).encode(), width=680)
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        table, = response.json()['tables']
        self.assertEqual(table['column_count'], 12)
        self.assertEqual(table['grid'][0][-1][0], '8policyyear')
        self.assertEqual([cell[0] for cell in table['grid'][-1][4:]], ['12.50', '13.50', '14.50', '', '', '', '', ''])

    def test_explicit_year_axis_with_reordered_conditions_and_extra_column(self):
        columns = (20, 85, 155, 200, 255, *range(320,720,50))
        head = ('Sex', 'PaymentTerm', 'Code', 'Age', 'PolicyTerm', *(f'{n}policyyear' for n in range(1, 9)))
        rows = [('Male', '3', '99', str(age), 'Lifetime', '12.50', '13.50', '', '', '', '', '', '')
                for age in range(18, 24)]
        self.body = pdf_with_content(positioned_rows([head, *rows], columns=columns).encode(), width=760)
        table, = self.get_layout('cash_value_table').json()['tables']
        self.assertEqual(table['column_count'], 13)
        self.assertEqual([cell[0] for cell in table['grid'][-1]], list(rows[-1]))

    def test_enumerated_table_resets_year_after_sex_switch(self):
        columns = (30, 95, 165, 215, 260)
        headers = ('Sex', 'Payment Term', 'Age', 'Year', 'Cash Value')
        first_rows = [headers, ('Male', '3', '18', '7', '125.30'), ('Male', '3', '18', '8', '130.25')]
        second_rows = [('Female', '3', '18', '1', '25.30'), ('Female', '3', '18', '2', '30.25')]
        commands = ['\n'.join([*(f'{x} 50 m {x} 150 l S' for x in (*columns, 330)),
                               *(f'30 {y} m 330 {y} l S' for y in (50, 83, 116, 150)),
                               positioned_rows(rows, columns=tuple(x + 4 for x in columns), top=135, step=33)])
                    for rows in (first_rows, second_rows)]
        writer = PdfWriter()
        for content in commands:
            writer.add_page(PdfReader(BytesIO(pdf_with_content(content.encode(), width=350))).pages[0])
        output = BytesIO()
        writer.write(output)
        self.body = output.getvalue()
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        first, second = response.json()['tables']
        self.assertEqual(second['continuation_of'], first['table_id'])

    def test_diagonal_native_watermark_is_filtered_with_page_evidence(self):
        baseline = self.get_layout('cash_value_table').json()
        self.body = table_pdf(b'BT /F1 23 Tf .819 .574 -.574 .819 95 18 Tm (SAMPLE 2025) Tj ET')
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        layout = response.json()
        mark, = layout['pages'][0]['watermarks']
        self.assertEqual((mark['source'], mark['status'], mark['text']), ('native', 'filtered', 'SAMPLE 2025'))
        self.assertEqual(layout['tables'][0]['grid'], baseline['tables'][0]['grid'])
        self.assertEqual(layout['source_sha256'], hashlib.sha256(self.body).hexdigest())

    def test_unidentified_diagonal_text_is_preserved_for_review(self):
        self.body = table_pdf(b'BT /F1 23 Tf .819 .574 -.574 .819 95 18 Tm (COVER NOTE) Tj ET')
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        layout = response.json()
        mark, = layout['pages'][0]['watermarks']
        self.assertEqual((mark['status'], mark['text']), ('needs_review', 'COVER NOTE'))
        self.assertEqual(layout['status'], 'completed_with_warnings')
        self.assertTrue(any('\n' in cell[0] for row in layout['tables'][0]['grid']
                            for cell in row if isinstance(cell, list)))

    def test_clauses_and_prospectuses_are_outside_layout_route(self):
        for kind in ('clause', 'prospectus'):
            with self.subTest(kind=kind):
                with patch.object(self.service.storage, 'get', side_effect=AssertionError('unexpected download')):
                    response = self.get_layout(kind)
                self.assertEqual(response.status_code, 415)

    @unittest.skipUnless(find_spec('cv2'), 'requires the OCR extra for raster grids')
    def test_mixed_numeric_page_retains_native_context_and_ocr_grid_evidence(self):
        self.body = scanned_tables(mixed=True)
        labels = table_predictions(['1', '2', '3'], score=.65)
        labels.append(([[105, 175], [150, 175], [150, 187], [105, 187]], 'OCR caption', .99))
        engine = FixedOcr(labels)
        with patch('baoxian_api.numeric_pdf.ocr.get_engine', return_value=engine):
            response = self.get_layout('rate_table')
        self.assertEqual(response.status_code, 200, response.text)
        layout = response.json()
        self.assertEqual(layout['schema'], 'mapping-input-v1')
        self.assertEqual(layout['source_sha256'], hashlib.sha256(self.body).hexdigest())
        self.assertEqual(layout['status'], 'completed_with_warnings')
        page, = layout['pages']
        self.assertEqual(page['content_type'], 'mixed')
        self.assertIn('ocr_low_confidence', page['review_reasons'])
        self.assertEqual(page['ocr']['engine_evidence'], engine.evidence)
        table, = layout['tables']
        self.assertEqual(table['grid'][0], [['1', 1, 1], ['12.50', 1, 1]])
        self.assertEqual(table['ocr_evidence']['observed_cells'][0]['confidence'], .65)
        self.assertEqual(page['ocr']['blocks'][0]['original_reference']['render_pixel_bbox'], [105, 218, 145, 235])
        self.assertEqual([c['text'] for c in layout['contexts']], ['Native title', 'OCR caption'])
        self.assertEqual(layout['contexts'][1]['source_block_ids'], [page['ocr']['blocks'][-1]['block_id']])

    @unittest.skipUnless(find_spec('cv2'), 'requires the OCR extra for raster grids')
    def test_ocr_watermark_withholds_intersecting_values(self):
        self.body = scanned_tables()
        predictions = table_predictions(['1', '2', '3'])
        predictions.append(([[110, 365], [425, 232], [433, 245], [118, 379]], 'SAMPLE 2025', .95))
        with patch('baoxian_api.numeric_pdf.ocr.get_engine', return_value=FixedOcr(predictions)):
            response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        layout = response.json()
        mark, = layout['pages'][0]['watermarks']
        self.assertEqual((mark['source'], mark['status']), ('ocr', 'needs_review'))
        grid = layout['tables'][0]['grid']
        self.assertIsNone(grid[0][1])
        self.assertEqual(grid[-1][1], ['12.50', 1, 1])

    @unittest.skipUnless(find_spec('cv2'), 'requires the OCR extra for raster grids')
    def test_mixed_table_uses_ocr_observations_inside_native_grid(self):
        self.body = scanned_tables(mixed=True, grid=False, vector_grid=True)
        predictions = table_predictions(['unused', '2', '3'])[1:-1]
        engine = FixedOcr(predictions)
        with patch('baoxian_api.numeric_pdf.ocr.get_engine', return_value=engine):
            response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        table, = response.json()['tables']
        self.assertEqual(table['grid'], [
            [['Year', 1, 1], ['12.50', 1, 1]],
            [['2', 1, 1], ['12.50', 1, 1]],
            [['3', 1, 1], None],
        ])
        cells = table['ocr_evidence']['observed_cells']
        self.assertEqual([c['source_method'] for c in cells], ['native', 'ocr', 'ocr', 'ocr', 'ocr'])

    @unittest.skipUnless(find_spec('cv2'), 'requires the OCR extra for raster grids')
    def test_scan_continuation_requires_aligned_confident_row_evidence(self):
        self.body = scanned_tables(count=3)
        engine = FixedOcr(table_predictions(['1', '2', '3']), table_predictions(['4', '5', '6']),
                         table_predictions(['7', '8', '9'], score=.50))
        with patch('baoxian_api.numeric_pdf.ocr.get_engine', return_value=engine):
            response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        first, second, third = response.json()['tables']
        self.assertEqual(second['continuation_of'], first['table_id'])
        self.assertEqual(second['continuation_evidence']['current_row_head'], '4')
        self.assertEqual(second['header_rows'], [])
        self.assertIsNone(third['continuation_of'])

    @unittest.skipUnless(find_spec('cv2'), 'requires the OCR extra for raster grids')
    def test_numeric_ocr_distinguishes_no_text_missing_grid_and_missing_model(self):
        self.body = scanned_tables(grid=False)
        for engine, failure, reason, status in (
            (FixedOcr([]), None, 'ocr_no_text_detected', 'needs_ocr'),
            (FixedOcr(table_predictions(['1'])), None, 'ocr_grid_missing', 'needs_review'),
            (None, RuntimeError('ocr_model_missing: model.onnx'), 'ocr_model_missing', 'needs_ocr'),
        ):
            with self.subTest(reason=reason):
                with patch('baoxian_api.numeric_pdf.ocr.get_engine', return_value=engine, side_effect=failure):
                    response = self.get_layout('cash_value_table')
                self.assertEqual(response.status_code, 200, response.text)
                layout = response.json()
                self.assertEqual(layout['status'], 'failed')
                self.assertEqual(layout['tables'], [])
                self.assertEqual(layout['pages'][0]['status'], status)
                self.assertIn(reason, layout['pages'][0]['review_reasons'])

    def test_invalid_pdf_and_source_hash_mismatch_are_reported(self):
        response = self.get_layout('rate_table', digest='0' * 64)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()['reason'], 'file_hash_mismatch')
        self.body = b'%PDF-1.4\ninvalid'
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()['reason'], 'invalid_pdf')

    def test_broken_xref_is_recovered_with_explicit_review(self):
        match = re.search(rb'startxref\s+(\d+)', self.body)
        offset = str(int(match.group(1)) + 1).encode()
        self.body = self.body[:match.start(1)] + offset + self.body[match.end(1):]
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        layout = response.json()
        self.assertEqual(layout['status'], 'partial')
        self.assertIn('pdf_xref_recovered', layout['pages'][0]['review_reasons'])
        self.assertTrue(layout['tables'])

    def test_rate_tail_keeps_aligned_dashes_and_excludes_footer(self):
        commands = []
        for age in range(9):
            for x, label in zip((40, 85, 130, 175, 220), (
                age, 100 + age, 200 + age if age < 6 else '-', 300 + age if age < 6 else '-', 400 + age,
            )):
                commands.append(text_at(x, 155 - 12 * age, label))
        # Sequential age text on the next line is not enough if the values
        # have shifted off the established columns.
        commands += [text_at(40, 47, 9), text_at(110, 47, '-'), text_at(200, 47, 999)]
        self.body = pdf_with_content('\n'.join(commands).encode())
        response = self.get_layout('rate_table')
        self.assertEqual(response.status_code, 200, response.text)
        tables = response.json()['tables']
        full = next(table for table in tables if table['grid'])
        by_age = {row[0][0]: [cell[0] for cell in row] for row in full['grid']}
        self.assertEqual(by_age['8'], ['8', '108', '-', '-', '408'])
        self.assertNotIn('9', by_age)

    def test_cash_parallel_tables_recover_columns_without_merging_contexts(self):
        # The left table's unit and the right table's title sit close enough
        # that a page-wide text line can otherwise join the two contexts.
        commands = [text_at(219, 175, 'CNY')]
        for left, title, base in [(25, 'Male', 100), (247, 'Female', 200)]:
            commands.append(text_at(left, 175, title))
            for x in (left, left + 55, left + 210):
                commands.append(f'{x} 46 m {x} 156 l S')
            for y in range(46, 157, 11):
                commands.append(f'{left} {y} m {left + 210} {y} l S')
            commands.append(text_at(left + 8, 148, 'Policy year'))
            for age in range(5):
                commands.append(text_at(left + 65 + 28 * age, 148, age))
            for year in range(1, 10):
                commands.append(text_at(left + 8, 148 - 11 * year, year))
                for age in range(5):
                    commands.append(text_at(left + 65 + 28 * age, 148 - 11 * year, base + year + age))
        self.body = pdf_with_content('\n'.join(commands).encode(), width=525)
        response = self.get_layout('cash_value_table')
        self.assertEqual(response.status_code, 200, response.text)
        layout = response.json()
        tables = sorted(layout['tables'], key=lambda table: table['bbox'][0])
        self.assertEqual([t['column_count'] for t in tables], [6, 6])
        for table, title, base in zip(tables, ('Male', 'Female'), (100, 200)):
            contents = [[cell[0] for cell in row] for row in table['grid']]
            self.assertIn(['1', *(str(base + age) for age in range(1, 6))], contents)
            self.assertIn(['9', *(str(base + age) for age in range(9, 14))], contents)
            context = next((c for c in layout['contexts'] if c['text'] == title), None)
            self.assertIsNotNone(context, layout['contexts'])
            self.assertEqual([item['table_id'] for item in context['relations']], [table['table_id']])
