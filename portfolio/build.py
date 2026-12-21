"""Build one offline HTML file. Only aggregates may cross the template boundary."""
from pathlib import Path
import csv
import hashlib
import json
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = Path.home()/'.config/home-credit-analytics'
OOF = ROOT/'oof-rebuild-20261127T151907Z/OOF_PREDICTIONS.csv'
RESULTS = ROOT/'stage5-task82-analysis-20261108T163504Z/RESULTS.json'


def require(test, message):
    if not test:
        raise ValueError(message)


def verify(path, expected):
    with path.open('rb') as f:
        require(hashlib.file_digest(f, 'sha256').hexdigest() == expected, path.name)


def metrics(y, p):
    """ROC trapezoids and stepwise average precision with exact ties grouped."""
    idx = np.argsort(-p, kind='stable')
    ends = np.r_[np.flatnonzero(np.diff(p[idx])) + 1, len(y)]
    tp = np.r_[0, y[idx].cumsum()[ends-1]]
    fp = np.r_[0, ends] - tp
    tpr, fpr = tp/tp[-1], fp/fp[-1]
    auc = (np.diff(fpr)*(tpr[1:]+tpr[:-1])/2).sum()
    ap = (np.diff(tpr)*tp[1:]/ends).sum()
    return [round(float(v), 6) for v in (auc, ap, np.mean((p-y)**2))]


def model(y, p, folds, check):
    require(np.all((p >= 0) & (p <= 1)) and abs(p.sum()-check)<0.00001, 'Score mismatch')
    cutoffs = sorted(set([0.0807]+[i/100 for i in range(1, 41)]))
    curve = []
    for t in cutoffs:
        flags = p >= t
        curve.append([t, int(flags.sum()), int(y[flags].sum())])
    # A tie crossing a capacity boundary stays together in the lower band.
    cuts = np.quantile(p, np.arange(1,10)/10)
    groups = np.searchsorted(cuts, p, side='left')
    bins = []
    for i in range(9,-1,-1):
        flag = groups == i
        bins.append([int(flag.sum()), int(y[flag].sum()), round(float(p[flag].mean()),6)])
    require(sum(b[0] for b in bins)==246008 and sum(b[1] for b in bins)==19860,'Score bands')
    # Retain only 101 population-level curve points, preserving score ties.
    order = np.argsort(-p, kind='stable')
    ends = np.r_[np.flatnonzero(np.diff(p[order])) + 1, len(y)]
    tp = np.r_[0, y[order].cumsum()[ends-1]]
    reviewed = np.r_[0, ends]
    fp = reviewed - tp
    x = np.linspace(0,1,101)
    roc = np.interp(x, fp/fp[-1], tp/tp[-1]).round(6).tolist()
    gains = np.interp(x, reviewed/len(y), tp/tp[-1]).round(6).tolist()
    return dict(roc=roc, gains=gains, metrics=metrics(y,p), folds=[metrics(y[folds==i],p[folds==i]) for i in np.unique(folds)],
                curve=curve, bins=bins, mean=round(float(p.mean()),7))


def interpretation():
    folder = ROOT/'modelling-artifacts/group5-20261109T132606Z'
    single, block = folder/'importance_summary.csv', folder/'grouped_importance.csv'
    verify(single, '654d9710baf1bf55722b514556d9ceeb795d8b0d641d8480749a70b1658dd395')
    verify(block, '7d263247787d4203937bb05ba7c9fd5b4b194ef5fac8bb2db798590c50ccc803')
    with single.open() as f:
        features = list(csv.DictReader(f))
    with block.open() as f:
        groups = list(csv.DictReader(f))
    result = []
    for name in ('gradient_boosted','logistic'):
        cols = [r for r in features if r['model']==name]
        require(len(cols)==127, 'Incomplete feature set')
        top = sorted(cols, key=lambda r: int(r['overall_rank']))[:10]
        ranked = [[r['feature'],float(r['importance_mean']),int(r['rank_min']),int(r['rank_max']),
                   [float(r[f'fold_{i}']) for i in range(1,6)]] for r in top]
        blocks = []
        for key in ('external_scores','affordability_amounts','time_offsets'):
            rows = [r for r in groups if r['model']==name and r['group']==key]
            require(len(rows)==5, key)
            fields = rows[0]['features'].split('|')
            joint = np.mean([float(r['group_importance_mean']) for r in rows])
            marginal = sum(float(r['importance_mean']) for r in cols if r['feature'] in fields)
            blocks.append([round(marginal,6),round(float(joint),6)])
        result.append(dict(top=ranked,blocks=blocks))
    return result


def capacity(y, scores):
    # Rank separately. Exclude a full boundary tie if including it exceeds the budget.
    orders = [np.sort(p)[::-1] for p in scores]
    data = []
    for percent in range(1,51):
        limit = len(y)*percent//100
        flags = [p>order[limit] for p,order in zip(scores,orders)]
        require(all(0 < mask.sum() <= limit for mask in flags),'Review budget')
        both, first, second, neither = [
            [int(mask.sum()), int(y[mask].sum())] for mask in
            (flags[0]&flags[1], flags[0]&~flags[1], ~flags[0]&flags[1], ~(flags[0]|flags[1]))]
        data.append([both, first, second, neither])
    return data


def audit_groups(y, scores):
    # Align one-to-one in memory. Only group counts leave this function.
    ids = np.loadtxt(OOF,delimiter=',',skiprows=1,usecols=0,dtype=np.int64)
    index = {int(v): i for i,v in enumerate(ids)}
    require(len(index)==len(y),'Nonunique scores')
    portfolio = ROOT/'m02-p3-portfolio-features-20261204/M02_P3_PORTFOLIO_FEATURES.csv'
    audit = ROOT/'m01-p3-fairness-attributes-20261204/M01_P3_FAIRNESS_ATTRIBUTES.csv'
    verify(portfolio,'972e08fb5925913e3f077640a08f35018c19b1ad6125d77771c8679544d6a9ef')
    verify(audit,'2c2dab0ca48e890d7cacbdcd64e7d4b92754acf5f660ddbdd8bd82fd7115f37a')
    dims = {}
    for path,fields in [(portfolio,['name_contract_type','name_income_type','name_housing_type']),
                        (audit,['age_band','code_gender','name_education_type'])]:
        seen = np.zeros(len(y),dtype=bool)
        groups = {k:{} for k in fields}
        with path.open() as f:
            for r in csv.DictReader(f):
                pos = index[int(r['sk_id_curr'])]
                require(not seen[pos],'Duplicate feature ID')
                seen[pos] = True
                for key in fields:
                    groups[key].setdefault(r[key],[]).append(pos)
        require(seen.all(),'Incomplete feature extract')
        for key,members in groups.items():
            summary = []
            for label,positions in members.items():
                if len(positions)<500:
                    continue
                yy = y[positions]
                records = []
                for p in scores:
                    pp = p[positions]
                    counts = []
                    for cutoff in (.05,.10,.15,.20):
                        take = pp>=cutoff
                        counts.append([int(take.sum()),int(yy[take].sum())])
                    records.append([round(float(pp.mean()),7),counts])
                summary.append([label,len(yy),int(yy.sum()),records])
            dims[key]=sorted(summary,key=lambda r:-r[1])
    return dims


def requested_amounts():
    """Stream the source CSV. Retain only product-level sums for verified OOF IDs."""
    from decimal import Decimal
    source = Path.home()/'Downloads/home-credit-default-risk/application_train.csv'
    verify(source, '52e96b895b1112e1c853f670e58372719c8441c5ed1c57ac2f7fad559d784f5f')
    with OOF.open() as f:
        labels = {r['sk_id_curr']:int(r['target']) for r in csv.DictReader(f)}
    require(len(labels)==246008, 'Missing validation IDs')
    totals = {k:[0,0,0,0] for k in ('Cash loans','Revolving loans')}
    with source.open() as f:
        cols = next(f).strip().split(',')
        require([cols[i] for i in [0,2,8]]==['SK_ID_CURR','NAME_CONTRACT_TYPE','AMT_CREDIT'], 'Credit schema')
        for line in f:
            key, _, tail = line.partition(',')
            if key not in labels:
                continue
            event = labels.pop(key)
            fields = next(csv.reader([tail]))
            units = Decimal(fields[7])*100
            require(units>0 and units==int(units), 'Amount precision')
            row = totals[fields[1]]
            row[0] += 1
            row[1] += event
            row[2] += int(units)
            row[3] += event*int(units)
    require(not labels and sum(r[1] for r in totals.values())==19860,'Incomplete credit amounts')
    return [[k,n,e,a/100,b/100] for k,(n,e,a,b) in totals.items()]


def build():
    verify(RESULTS,'803e3871a9821187fdd46e95c1000cf1804cb1c4e77bb4c4fd4d71f20480b597')
    verify(OOF,'16df573a404ab26129e3a3b94440347b654ec67eaf0a37669bc9c9029f1a6662')
    report = json.loads(RESULTS.read_text())
    data = {a['name'][:2]: a['rows'] for a in report['analyses']}
    contracts = {}
    for loan, income, n, e, _ in data['q1']:
        key = (loan, income if income in ('Working','Commercial associate','State servant','Pensioner') else 'Other income categories')
        count, events = contracts.get(key, (0,0))
        contracts[key] = (count+n, events+e)
    segments = [[*k,*v] for k,v in contracts.items()]
    history = [[list(row[:3]) for row in data[k]] for k in ['q4','q3']]
    for table in [segments,*history]:
        require([sum(row[i] for row in table) for i in [-2,-1]]==[307511,24825], 'Population mismatch')
    y,fold,gb,lr = np.loadtxt(OOF,delimiter=',',skiprows=1,usecols=(1,2,3,4),unpack=True)
    require(len(y)==246008 and y.sum()==19860 and len(np.unique(fold))==5, 'Training split')
    models=[model(y,gb,fold,19870.834897773),model(y,lr,fold,19865.211347421)]
    payload = dict(requests=requested_amounts(),capacity=capacity(y,(gb,lr)), audit=audit_groups(y,(gb,lr)), drivers=interpretation(),
                   segments=segments,history=history,models=models,
                   ratios=[[float(r[3]),float(r[4])] for r in sorted(data['q2'])])
    html=(HERE/'template.html').read_text()
    require(html.count('__DATA__')==1,'Template marker')
    html=html.replace('__DATA__',json.dumps(payload,allow_nan=False,separators=(',',':')).replace('<','\\u003c'))
    (HERE/'index.html').write_text(html)
    for m in models:
        print(m['metrics'],m['curve'][10],m['bins'][0])


if __name__=='__main__':
    build()
