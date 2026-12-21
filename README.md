# Home Credit | Executive Decision Centre

[Open the interactive dashboard](https://raskolnikov10884498.github.io/home-credit-analytics/)

How much repayment difficulty could a review team identify within a limited budget? At a 10% review ceiling, gradient boosting flagged 6,600 of 19,860 historical events across 246,008 out-of-fold applications. The same queue included 17,994 applications without a recorded event.

The decision brief connects nine findings to supporting analysis. Use the business case to test staffing and cost assumptions, then stress-test the queue as the event rate changes. The exposure view separates requested credit from realised losses.

## Evidence and limitations

The [Home Credit Default Risk dataset](https://www.kaggle.com/competitions/home-credit-default-risk/data) contains 307,511 labelled applications. Model comparisons use only the out-of-fold training subset. The financial scenarios illustrate assumptions. Historical data alone cannot establish whether manual review would improve outcomes.

## Run locally

Open [portfolio/index.html](portfolio/index.html) in a browser. The dashboard works offline. See the [analysis and build notes](portfolio/README.md) for methods, data requirements and validation. GitHub Actions tests the committed snapshot and publishes only the standalone HTML file.
