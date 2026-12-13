import unittest
import gzip
from tempfile import TemporaryDirectory
from support import DEV,Path,sys
sys.path.insert(0,str(DEV/'skills/insurance-intake-audit/scripts'))
from audit_pair import audit,digest
import pin

class Boundaries(unittest.TestCase):
    def test_real_pinned_sources(self):
        from support import JOB
        a=JOB/'blind-rate/509.rows.tsv.gz'
        b=JOB/'rate-revision/509/rate.rows.tsv.gz'
        report=audit('rate',a,b,digest(a),digest(b))
        self.assertTrue(report['keys_and_page_only'])
        self.assertFalse(report['production_approved'])
        self.assertEqual(660,report['numeric']['equal'])

    def test_fail_closed(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            a=root/'reference.gz';b=root/'candidate.gz'
            def write(p,rs):
                with gzip.open(p,'wt',encoding='utf8')as f:f.writelines(rs)
            line='main\t终身\t趸交\t0\t男\t1\t100.01\t1\tA1\n'
            write(a,[line])
            for rows in ([],[line,line],[line.replace('趸交','1年交')],[line.replace('100.01','100.02')],[line.replace('100.01','')],[line.replace('男','女')]):
                write(b,rows)
                self.assertFalse(audit('cash',a,b,digest(a),digest(b))['keys_and_page_only'])
            write(b,[line.replace('100.01','100.0 1')])
            self.assertFalse(audit('cash',a,b,digest(a),digest(b))['keys_and_page_only'])
            with self.assertRaises(ValueError):audit('cash',a,a,digest(a),digest(a))
            with self.assertRaises(ValueError):audit('cash',a,b,digest(a),'0'*64)
            bundle=root/'files';bundle.mkdir()
            p=bundle/'file';p.write_text('fixed')
            lock=root/'receipt.json'
            h=pin.make(bundle,['**/*'],lock)
            self.assertEqual(1,pin.verify(bundle,lock,h))
            p.write_text('altered')
            with self.assertRaises(ValueError):pin.verify(bundle,lock,h)

if __name__=='__main__':unittest.main()

