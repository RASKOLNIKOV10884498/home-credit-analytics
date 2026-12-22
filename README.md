# Home Credit | Executive Decision Centre

[**Open dashboard ↗**](https://raskolnikov10884498.github.io/home-credit-analytics/) · [Engineering guide](ENGINEERING.md) · [Model validation](modelling/README.md) · [Dashboard guide](portfolio/README.md) · [GitHub checks](https://github.com/RASKOLNIKOV10884498/home-credit-analytics/actions/workflows/engineering.yml)

PostgreSQL · Python · dbt · scikit-learn · GitHub Actions

**How much repayment difficulty can a limited review team identify?** At a 10% review ceiling, gradient boosting flagged **6,600 of 19,860 historical events**. The same queue included 17,994 applications without recorded difficulty. Those reviews also consume staff time.

[![Home Credit decision brief showing 33.2% coverage of recorded repayment difficulties](assets/overview.png)](https://raskolnikov10884498.github.io/home-credit-analytics/)

## What the numbers show

| Review ceiling | Events flagged | Share of 19,860 events |
| --- | ---: | ---: |
| 5% | 3,990 | 20.1% |
| 10% | 6,600 | 33.2% |
| 20% | 10,285 | 51.8% |

In **Business case**, adjust staffing, cost per review and assumed effectiveness. Then use **Stress test** to see how a change in the event rate affects workload. A pilot would need to measure whether intervention improves outcomes before the team could estimate actual savings.

## Evidence and limits

The [Home Credit Default Risk dataset](https://www.kaggle.com/competitions/home-credit-default-risk/data) contains 307,511 labelled applications. The comparison uses out-of-fold predictions for 246,008 training applications. A 10% workload ceiling limits the queue size. A probability cutoff of 0.10 produces a different queue.

[Comparison methods](portfolio/README.md#interpreting-the-metrics) · [Findings](portfolio/README.md#reading-the-findings) · [Business case preview](assets/business-case.png) · [Validation tests](portfolio/test_build.py)

## Trace one application

The [runnable example](ENGINEERING.md#run-the-demo) loads four generated CSVs into a temporary PostgreSQL cluster, rejects an identical replay and builds the dbt views. One application has three prior applications and two bureau accounts. The [SQL model](dbt/models/mart/fact_application_risk.sql) preserves one row for that application.

[Ingestion](src/home_credit_analytics/loader.py) · [Five business questions](ENGINEERING.md#business-questions) · [127 candidate features](modelling/extract.py) · [Five-fold validation](modelling/repro/run_oof.py)

## Verify locally

Open [portfolio/index.html](portfolio/index.html) offline. To check the committed aggregates, use Python with NumPy installed.

```sh
cd portfolio
python3 -m unittest test_build.py
```

The [rebuild notes](portfolio/README.md#rebuild-from-existing-evidence) describe the private inputs required to regenerate the dashboard. This case study makes no holdout or leaderboard claim.

[Run the dashboard accessibility and keyboard checks](.github/browser/README.md)
