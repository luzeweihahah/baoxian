from copy import deepcopy
from hashlib import sha256
from importlib.util import find_spec
import json
import unittest

from baoxian_api.independent_audit.picture_check import check_picture


def fixture():
    r = dict(id='p2-0',page=2,bbox=[0,0,90,24],xs=[0,150,300,450],
             ys=[0,80,120],split=40,parents=[0,1,2,3],groups=[0,1,2,1,2],
             cells=[[0],[0,0],[0,0]],pixels_sha256='p',atlas_sha256='a')
    anchor = '陈女士（40周岁）为自己投保，交费期间为3年，年交保险费20元，基本保险金额为200元，红利领取方式为累积生息。单位：人民币元'
    paths = [['保单年度'],['年交保险费'],['累计保险费']]
    case = dict(age=40, sex='女',years=3,premium=20,insured=200,payout='累积生息',unit='人民币元')
    source = dict(schema='picture-source-v1',source_sha256='a',pages=[[anchor],[]],regions=[r],issues=[])
    review = {'p2-0':dict(pixels_sha256='p',atlas_sha256='a',digits='120',all_glyphs_checked=True,
                          context_page=1,case=case,anchor=anchor,paths=paths)}
    return source,review


@unittest.skipUnless(find_spec('cv2') and find_spec('numpy'), 'install independent-audit extra')
class PictureAuditTests(unittest.TestCase):
    def setUp(self):
        from baoxian_api.independent_audit.picture_source import freeze
        self.freeze = freeze
        self.source,self.review = fixture()
        self.data = json.dumps(freeze(self.source,self.review)).encode()
        self.digest = sha256(self.data).hexdigest()
        paths = self.review['p2-0']['paths']
        self.context = dict(age=40,sex='女',payment_years=3,annual_premium_yuan=20,basic_sum_insured_yuan=200,
                            dividend_option='累积生息',unit='人民币元',scenario_source_page=1,
                            header_grid_rows=2,semantic_header_levels=2,row_axis='保单年度',
                            row_axis_values=[1],columns=3,body_rows=1,column_header_paths=paths)
        self.t = dict(table_id='t',page=2,bbox=[0,0,90,24],x_edges=[0,30,60,90],y_edges=[0,8,16,24],
                      header_rows=[0,1],row_count=3,column_count=3,
                      grid=[[[p[0],2,1] for p in paths],[-1,-1,-1],[['1',1,1],['20',1,1],['20',1,1]]],
                      illustration_review=dict(context=self.context,column_header_paths=deepcopy(paths),
                                               numeric_slots_verified=3),
                      ocr_cell_evidence=[dict(row=2,column=j,source_bbox=[j*30,16,j*30+30,24]) for j in range(3)])
        self.candidate = dict(source_sha256='a',page_count=2,tables=[self.t])

    def score(self):
        return check_picture(self.data,self.digest,json.dumps(self.candidate).encode())

    def test_control(self):
        self.assertEqual(self.score()['status'],'pass')
        self.assertEqual(self.score()['counts']['amounts'],2)

    def test_changed_image_or_review(self):
        for field,val in [('atlas_sha256','tampered'),('pixels_sha256','other'),('digits','12'),
                          ('all_glyphs_checked',False),('context_page',2),('digits','123')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                review = deepcopy(self.review)
                review['p2-0'][field] = val
                self.freeze(self.source,review)
        with self.assertRaises(ValueError):
            check_picture(self.data+b' ',self.digest,b'{}')

    def test_unresolved_source(self):
        self.source['issues'].append(['unreadable'])
        with self.assertRaises(ValueError):
            self.freeze(self.source,self.review)

    def test_wrong_coverage(self):
        self.candidate['tables'] = []
        self.assertIn('missing_slot',self.score()['issue_counts'])
        self.candidate['tables'] = [self.t,self.t]
        self.assertIn('invalid_table',self.score()['issue_counts'])

    def test_scenario(self):
        for k,v,reason in [('age',45,'case'),('sex','男','wrong_binding'),('unit','万元','case'),
                           ('scenario_source_page',2,'context_page'),('payment_years',4,'case')]:
            old=self.context[k]
            self.context[k]=v
            self.assertIn(reason,self.score()['issue_counts'])
            self.context[k]=old

    def test_equal_amounts_under_swapped_headers(self):
        self.t['grid'][0][1:] = self.t['grid'][0][:0:-1]
        for d in (self.context,self.t['illustration_review']):
            p=d['column_header_paths']
            p[1:]=p[:0:-1]
        self.assertIn('relocated_key',self.score()['issue_counts'])

    def test_digits_are_strict(self):
        self.t['grid'][2][1][0]='2O'
        self.assertIn('invalid_digits',self.score()['issue_counts'])

    def test_geometry_and_duplicate_evidence(self):
        self.t['y_edges'][1]+=2
        self.t['ocr_cell_evidence'][1]=self.t['ocr_cell_evidence'][0]
        self.assertIn('geometry',self.score()['issue_counts'])
        self.assertIn('invalid_coordinate',self.score()['issue_counts'])
