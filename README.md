# Home Credit | Executive Decision Centre

[**Open dashboard ↗**](https://raskolnikov10884498.github.io/home-credit-analytics/) · [Project guide](portfolio/README.md) · [Analysis code](portfolio/build.py) · [GitHub checks](https://github.com/RASKOLNIKOV10884498/home-credit-analytics/actions/workflows/pages.yml)

Python · NumPy · Credit risk · Model validation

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

## Verify locally

Open [portfolio/index.html](portfolio/index.html) offline. To check the committed aggregates, use Python with NumPy installed.

```sh
cd portfolio
python3 -m unittest test_build.py
```

The [rebuild notes](portfolio/README.md#rebuild-from-existing-evidence) describe the private inputs required to regenerate the dashboard. This case study makes no holdout or leaderboard claim.
