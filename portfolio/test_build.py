"""Run with python3 -m unittest test_build.py inside portfolio/."""
import json
import unittest
import numpy as np
from build import metrics, HERE

class TestDashboard(unittest.TestCase):
    def test_requested_amounts(self):
        page = (HERE / 'index.html').read_text()
        rows = json.JSONDecoder().raw_decode(page.split('const D=', 1)[1])[0]['requests']
        self.assertEqual([sum(row[i] for row in rows) for i in range(1, 5)],
                         [246008, 19860, 147411254025, 11092694643])
        for _, count, events, requested, associated in rows:
            self.assertTrue(0 < events < count)
            self.assertTrue(0 < associated < requested)

    def test_metrics(self):
        y = np.array([0, 0, 1, 1])
        self.assertEqual(metrics(y, y), [1, 1, 0])
        self.assertEqual(metrics(y, np.full(4,.5)), [.5,.5,.25])
        self.assertEqual(metrics(y, np.array([.1,.4,.35,.8])), [.75,.833333,.158125])

    def test_aggregates(self):
        page=(HERE/'index.html').read_text()
        for forbidden in ['sk_id_curr','/Users/', 'p_gradient_boosted','p_logistic','__DATA__']:
            self.assertNotIn(forbidden,page)
        data=json.JSONDecoder().raw_decode(page.split('const D=',1)[1])[0]
        for segment in [data['segments'],*data['history']]:
            self.assertEqual([sum(row[i] for row in segment) for i in [-2,-1]],[307511,24825])
        for m in data['models']:
            self.assertEqual(len(m['folds']),5)
            self.assertEqual(len(m['curve']),41)
            self.assertEqual([sum(b[i] for b in m['bins']) for i in [0,1]],[246008,19860])
            for name in ['roc','gains']:
                self.assertEqual(len(m[name]),101)
                self.assertEqual(sorted(m[name]),m[name])
                self.assertEqual(m[name][-1],1)
            last=246008
            for t,n,e in m['curve']:
                self.assertTrue(0<e<=19860 and e<=n<=last and n-e<=226148)
                last=n
        self.assertEqual(data['models'][0]['curve'][10],[.1,64455,11958])
        self.assertEqual(data['models'][1]['curve'][10],[.1,64106,11745])

    def test_analytical_views(self):
        import csv
        from build import ROOT
        page=(HERE/'index.html').read_text()
        data=json.JSONDecoder().raw_decode(page.split('const D=')[1])[0]
        self.assertEqual(len(data['capacity']),50)
        last=[0,0]
        for i,groups in enumerate(data['capacity'],1):
            self.assertEqual([sum(r[j] for r in groups) for j in (0,1)],[246008,19860])
            for n,e in groups:
                self.assertTrue(0<=e<=n)
            for m in (0,1):
                n=groups[0][0]+groups[1+m][0]
                self.assertTrue(last[m]<=n<=i*246008//100)
                last[m]=n
        self.assertEqual(data['capacity'][9],[[18793,5499],[5801,1101],[5794,980],[215620,12280]])
        for model in data['drivers']:
            self.assertEqual(len(model['top']),10)
            for _,mean,lo,hi,folds in model['top']:
                self.assertAlmostEqual(sum(folds)/5,mean,7)
                self.assertTrue(1<=lo<=hi<=127)
        self.assertEqual(len(data['audit']),6)
        for dim,groups in data['audit'].items():
            for _,n,e,scores in groups:
                self.assertGreaterEqual(n,500)
                for p,points in scores:
                    self.assertTrue(0<=p<=1)
                    for r,h in points:
                        self.assertTrue(0<=h<=e and 0<=r-h<=n-e)
            if dim in ('age_band','name_contract_type','name_housing_type'):
                self.assertEqual(sum(g[1] for g in groups),246008)
                self.assertEqual(sum(g[2] for g in groups),19860)
                for m in (0,1):
                    for i,t in enumerate([.05,.10,.15,.20]):
                        pair=[sum(g[3][m][1][i][j] for g in groups) for j in (0,1)]
                        self.assertEqual(pair,next(r[1:] for r in data['models'][m]['curve'] if r[0]==t))
        baseline=ROOT/'fairness-execution-20261204'
        if not baseline.exists():
            self.skipTest('Independent local audit files unavailable')
        for name,expected in [('ap02_intervals',11),('ap03_disparity_ratios',44)]:
            checked=0
            with (baseline/(name+'.csv')).open() as f:
                for row in csv.DictReader(f):
                    if row['attribute'] not in data['audit']:
                        continue
                    group=next(g for g in data['audit'][row['attribute']] if g[0]==row['level'])
                    self.assertEqual(int(row['n']),group[1])
                    if name=='ap02_intervals':
                        self.assertEqual(int(row['positives']),group[2])
                    else:
                        t=float(row['threshold'])
                        if t not in [.1,.2]:
                            continue
                        value=group[3][int(row['model']=='p_logistic')][1][1 if t==.1 else 3][0]
                        self.assertAlmostEqual((1-float(row['approval_rate']))*group[1],value,5)
                    checked+=1
            self.assertEqual(checked,expected)

if __name__=='__main__':
    unittest.main()
