"""离线回归。只读原格和既有 results.json。"""
from copy import deepcopy
import unittest
import study as s

class StudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s.B,s.V,s.N,s.A=s.features()
        groups=s.cases(264)
        s.published={1:groups[0],5:groups[1]}

    def test_reference_annual_and_cumulative(self):
        for _,f,c,_,_ in s.published.values():
            full=s.expand(f,c)
            for y in f:
                self.assertEqual(full[y],f[y])
                self.assertAlmostEqual(sum(full[k] for k in range(1,y+1)),c[y],places=6)

    def test_holdout_isolation(self):
        for a,b in [(5,1),(1,5)]:
            original=s.published[b]
            try:
                clean=s.cross(a,b)
                changed=deepcopy(original)
                for col in (1,2,4):
                    for year in changed[col]:
                        changed[col][year]*=7
                s.published[b]=changed
                dirty=s.cross(a,b)
                for m in s.METHODS:
                    self.assertEqual(clean['models'][m]['freeze_ratio'],dirty['models'][m]['freeze_ratio'])
                self.assertNotEqual(clean['models']['paid_target_y5']['freeze_ratio'],dirty['models']['paid_target_y5']['freeze_ratio'])
            finally:
                s.published[b]=original

    def test_frozen_shape_no_rescaling(self):
        src=s.expand(*s.published[5][1:3])
        for n in (1,3,10):
            pred=s.predict(src,5,n,'progress_stock')
            stop=max(5,n)
            for y in range(stop+2,66):
                self.assertAlmostEqual(pred[y]/pred[y-1],src[y]/src[y-1])
            self.assertGreater(abs(sum(pred.values())-sum(src.values())*pred[65]/src[65]),1)

    def test_cash_holdout_has_no_future_balance_inputs(self):
        _,f,c,_,_=s.cases(214)[1]
        data=s.cash_holdout(f,c)
        noisy={y:(v if y<=5 or y in data['test'] else v*100) for y,v in c.items()}
        self.assertEqual(s.cash_holdout(f,noisy),data)
        self.assertTrue(set(data['train_annual']).isdisjoint(data['test']))

    def test_report(self):
        j=s.read(s.HERE/'results.json')
        self.assertEqual(j['cross'],[s.cross(5,1),s.cross(1,5)])
        self.assertEqual(sum(len(d['years']) for d in j['cases']),142)
        self.assertEqual(sum(d['loo']['geo']['all']['n'] for d in j['cases']),130)

if __name__=='__main__':unittest.main()
