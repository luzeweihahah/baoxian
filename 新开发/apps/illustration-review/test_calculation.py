from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from calculation import Calculation,column_bindings,evidence_page,split_request,project_years


class Table:
    def __init__(self):
        self.count=0

    def trial(self,pid,request):
        self.count+=1
        return {'case':{'conditions':request,'tables':[{'columns':[], 'rows':[{'year':1},{'year':2}]}]}}


class ProjectionTests(unittest.TestCase):
    def test_page_reuses_full_output_by_condition_and_product(self):
        provider=Table()
        calc=Calculation({'1':{'calculator':'rule'},'2':{'calculator':'rule'}},{'rule':provider})
        trial=calc.request(1,'trial',{'age':30,'amount':10})
        page=calc.request(1,'page',{'conditions':{'amount':10,'age':30},'offset':1,'limit':1})
        self.assertEqual(page['rows'],[{'year':2}])
        self.assertEqual(len(trial['case']['tables'][0]['rows']),2)
        self.assertEqual(provider.count,1)
        calc.request(1,'full',{'age':31,'amount':10})
        calc.request(2,'trial',{'age':30,'amount':10})
        self.assertEqual(provider.count,3)
        with self.assertRaises(ValueError):
            calc.request(1,'page',{'conditions':{'age':30,'amount':10},'table_index':1})

    def test_two_products_do_not_block_each_other(self):
        started,finished=Event(),Event()
        class Probe(Table):
            def trial(self,pid,request):
                if pid==1:
                    started.set()
                    if not finished.wait(4):
                        raise AssertionError('unrelated product blocked')
                else:
                    finished.set()
                return super().trial(pid,request)
        calc=Calculation({'1':{'calculator':'rule'},'2':{'calculator':'rule'}},{'rule':Probe()})
        with ThreadPoolExecutor(2) as pool:
            future=pool.submit(calc.request,1,'trial',{})
            self.assertTrue(started.wait(2))
            calc.request(2,'trial',{})
            future.result()

    def test_years_keep_only_requested_metric_and_do_not_infer_extra_benefits(self):
        columns=[dict(headers=[label],label=label,category='guaranteed',unit='yuan',evidence_refs=['src'])
                 for label in ['当年度末退保金','现金价值','航空意外身故保险金','身故保险金']]
        table=dict(columns=columns,rows=[dict(year=3,cells=[dict(amount=str(n)) for n in (123,0,43,99)])])
        case=dict(tables=[table],conditions={'age':40})
        bindings=column_bindings(table)
        self.assertEqual(bindings,{'cash_value':1,'surrender':0,'death_benefit':3})
        result=project_years(1,case,[3],['cash_value'],bindings)
        self.assertEqual(result['rows'],[{'year':3,'cash_value':'0'}])
        columns.append(columns[-1])
        self.assertNotIn('death_benefit',column_bindings(table))
        with self.assertRaises(ValueError):split_request({'years':[True]})
        with self.assertRaises(ValueError):split_request({'years':[1],'metrics':['undefined']})

    def test_evidence_after_first_page_and_page_filter(self):
        rules=[dict(formula_id=i,title=str(i),document_id=7,pages=[{'page_number':2},{'page_number':5}],
                    citations=[{'quote':'first'},{'quote':'last'}]) for i in range(1,12)]
        self.assertEqual(evidence_page(1,rules)['next_offset'],10)
        self.assertEqual(evidence_page(1,rules,offset=10)['formulas'][0]['formula_id'],11)
        result=evidence_page(1,rules,formula_id=11,page=5)
        self.assertEqual(result['total'],1)
        self.assertEqual(result['references'][0]['citation']['quote'],'last')
        with self.assertRaises(ValueError):evidence_page(1,rules,formula_id=100)
