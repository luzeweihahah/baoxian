"""Run with -B. Integration cases use temporary folders, never the old published outputs."""
import gzip
from importlib import import_module
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import worker
from worker import ledger, render, inputs
from worker_kit import DEV, BATCH, Product, load_live
from worker_read import pieces


class ReadTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=DEV/'.runtime')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root/'seen.db'

    def take(self, data, **kw):
        with ledger(self.db) as conn:
            return render(data, conn, **kw)

    def test_change_and_revert(self):
        rows = [('b:1', '原文甲'), ('b:2','原文乙')]
        self.assertEqual(self.take(rows)[2], 2)
        self.assertEqual(self.take(rows+rows)[2], 0)
        diff = self.take([rows[0], ('b:2','变化')])
        self.assertEqual(diff, ('b:2 变化\n',False,1))
        self.assertEqual(self.take(rows)[2],1)
        self.assertEqual(self.take(rows,repeat=True)[2], 2)
        self.assertNotIn('原文甲'.encode(), self.db.read_bytes())
        with ledger(self.root/'other.db') as db:
            self.assertEqual(render(rows,db)[2], 2)

    def test_page_unchanged_and_reopen(self):
        rows = [('b:1','汉字🟢'*1240), ('b:2','尾行')]
        for repeat in (False,True):
            text = ''
            for page in range(50):
                body, more, sent = self.take(rows,budget=1200,repeat=repeat and page==0)
                self.assertLessEqual(len(body.encode()),1200)
                self.assertGreater(sent,0)
                text += ''.join(line.split(' ',1)[1] for line in body.splitlines() if line.startswith('b:'))
                if not more:
                    break
            self.assertEqual(text, ''.join(val for key,val in rows))
            self.assertEqual(self.take(rows)[2],0)

    def test_failure_does_not_consume_page(self):
        with self.assertRaises(RuntimeError):
            with ledger(self.db) as conn:
                render([('x','content')],conn)
                raise RuntimeError('delivery failed')
        self.assertEqual(self.take([('x','content')])[2],1)

    def test_overlap_and_nested_api(self):
        pr = Product(267)
        self.take(inputs(pr,['b:142-146','b:143-145']))
        x = self.take(inputs(pr,['b:144-147']))
        self.assertIn('b:147@',x[0])
        self.assertNotIn('b:146@',x[0])
        self.assertEqual(x[2],1)
        x = self.take(inputs(pr,['api:api.full_illustration_contract:Table','code:live:run_trial']))
        self.assertIn('conditions',x[0])
        self.assertIn('def run_trial',x[0])
        self.assertEqual(self.take(inputs(pr,['code:live:run_trial']))[2],0)

    def test_source_row_and_index_bounds(self):
        pr = Product(267)
        source = list(pieces(pr,['tb:3:h,2','b?交清增额保险']))
        self.assertIn('100000',source[2][1])
        self.assertIn('购买交清增额保险',''.join(s for _,s in source))
        for query in ['b:30000','code:../../../x:hello','api:x/y','tb:3:18','ref:../../docs']:
            with self.assertRaises(ValueError):
                list(pieces(pr,[query]))

    def test_init_is_exclusive(self):
        with patch.object(worker,'DEV',self.root):
            product = Product(267)
            worker.initial_script(product)
            path = self.root/'scripts/intake_267/build267.py'
            compile(path.read_bytes(),str(path),'exec')
            path.write_bytes(b'local edits')
            worker.initial_script(product)
            self.assertEqual(path.read_bytes(),b'local edits')
            with self.assertRaises(ValueError):
                worker.initial_script(Product(17))

    def test_entire_batch(self):
        catalog = json.loads((BATCH/'catalog.json').read_bytes())
        for p in catalog['products']:
            with self.subTest(pid=p['id']):
                product = Product(p['id'])
                card = dict(inputs(product,['start']))
                self.assertTrue({'b','r','c','v'} <= card.keys())
                self.assertIn(p['name'],card['product'])
                if product.merged:
                    self.assertEqual(product.sources['brochure']['layout_sha256'],product.merged)


def run_product(n):
    live = load_live()
    pr = Product(n)
    pr.read_sources()
    archive = (pr.out/f'published/{n}.json.gz').read_bytes()
    prior = json.loads(gzip.decompress(archive))
    snap = prior['snapshot']
    reg = snap['full_illustration_registration']['registration']
    opts = {k:v for k,v in prior['options'].items() if k not in ('contract','release','registration')}
    rules = {a:snap[a] for a in ('benefit_registry','formulas','illustration_adapters','publication','tree')}
    extras = {k:reg[k] for k in ('pending','contract_term','cash_scenarios','scenario_axis_contracts',
                                'coefficient_facts','addition_scenarios') if reg.get(k)}
    extra_snapshot = {k:snap[k] for k in ('paid_up_purchase_role',) if k in snap}
    pkg = pr.project(rules,reg['evidence'],reg['tables'],snap['rates'],snap['cash_values'],opts,
                     registration=extras,snapshot=extra_snapshot)
    if pkg != prior:
        raise AssertionError([k for k in prior if prior[k] != pkg.get(k)])
    sys.path.insert(0, str(DEV/f'scripts/intake_{n}'))
    verify = import_module(f'verify{n}').verify
    old = json.loads((pr.out/'verification.json').read_bytes())
    with TemporaryDirectory(dir=DEV/'.runtime') as temp:
        pr.out = Path(temp)
        # Preserve both existing encodings (maximum gzip for 266 and level 4 for 267).
        pr.verify_and_save(live,pkg,verify,compresslevel=9 if archive[8]==2 else 4)
        fresh = json.loads((pr.out/'verification.json').read_bytes())
        # Each run records its own timings. All other trace and business fields must match.
        for report in (fresh,old):
            for trial in report['trials']:
                trial.get('trace',{}).pop('elapsedMs',None)
        for key in ('trials','negative','rejected','missing_cell_test'):
            if fresh.get(key) != old.get(key):
                diffs = [(i,k,str(v)[:105],str(b.get(k))[:105])
                         for i,(a,b) in enumerate(zip(old.get(key,[]),fresh.get(key,[])))
                         if isinstance(a,dict) and isinstance(b,dict) for k,v in a.items() if b.get(k)!=v]
                raise AssertionError(f'#{n} {key} {diffs[:3]}')
        if (pr.out/f'published/{n}.json.gz').read_bytes() != archive:
            raise AssertionError(f'#{n} 压缩存档字节不同')
        worker.status(pr)


if __name__ == '__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--product' and sys.argv[2] in ('266','267'):
        run_product(int(sys.argv[2]))
    else:
        unittest.main()
