# Home Credit dashboard

Open `index.html` in a browser. All calculations shown to visitors use embedded aggregates. No server, database connection, login, application IDs or individual predictions are required.

## Executive Decision Centre

The dashboard opens with four views. Each has a CSV export.

- **Decision brief** links nine findings and proposed actions to the supporting analysis.
- **Business case** scales the selected model's historical review and event counts to a monthly application volume. The default scenario assumes 10,000 applications, 20 minutes per review, three analysts with 120 productive hours each and 12 currency units per review. The assumed benefit is 500 units for each flagged event helped, with 10% helped. Net benefit subtracts the cost of every review. These inputs are illustrative. The data do not measure intervention impact.
- **Stress test** changes the event rate while holding the historical true and false positive rates fixed. The resulting queue may exceed available staff hours.
- **Exposure & actions** separates requested credit associated with repayment difficulty from realised losses. It also sets out proposed owners and measures for validation.

Rebuilding the requested amounts requires the original local file at `~/Downloads/home-credit-default-risk/application_train.csv`. Only the 246,008 applications with out-of-fold predictions enter this calculation. The dashboard embeds totals by loan type. R3 remains on hold.

## Supporting analysis

1. **Overview** shows how often repayment difficulty was recorded and why a high event rate can coexist with low event volume.
2. **Profiles** compares loan and income categories. Four small income categories are pooled. Groups under 100 applications are omitted from the rate chart.
3. **Credit history** separates missing reports from reports with no overdue record. Each population reconciles to the full labelled total.
4. **Models** compares logistic regression and gradient boosting across five outer folds. Select a score band to compare estimated and observed rates.
5. **Review lab** simulates 41 thresholds per model. The matrix, review queue, ROC curve and cumulative gains update together. Historical flags indicate review workload only.
6. **Model reliance** compares the ten largest average precision drops for each model and shows all five fold values for each feature. The separate November 9 feature study shuffled inputs three times per fold. Grouped shuffles preserve within-block correlations. These results measure model sensitivity, not causal effects.
7. **Review capacity** compares both models at 50 common workload ceilings. Four mutually exclusive groups show where the models overlap and disagree. At each ceiling, round the limit down to a whole application and exclude a tie if the full tie would exceed the limit. Random coverage is the expected coverage of uniformly selecting the budgeted share of applications.
8. **Error analysis** compares six descriptive dimensions, four common score cutoffs and two models. Every comparison uses the same cutoff across groups. The view excludes levels with fewer than 500 applications and displays the omitted count. Confidence intervals use the 95% Wilson formula with z = 1.96. They condition on saved scores and do not correct for group selection or model refitting.
9. **Data & methods** separates the descriptive sample, validation split, sealed holdout and unlabelled test file.

## Rebuild from existing evidence

From this directory use Python 3.12 with NumPy 2.x.

```sh
python3 build.py
python3 -m unittest test_build.py
```

The script reads existing private artifacts under the local Home Credit configuration directory. It verifies the input file fingerprints before reading any scores.

- November 8 Stage 5 Q1–Q5 aggregate results, definition 2026-11-08.1, load 1
- November 27 out-of-fold rebuild with one saved prediction per training application per model
- November 9 feature and grouped permutation summaries from the earlier interpretation study
- December 4 portfolio and fairness extracts matched to the validation sample by application ID in memory. Build checks reject duplicate, unexpected or missing matches.

The independent tests compare available age, gender and education totals against AP-02 and 10% and 20% flag rates against AP-03. The tests also check the capacity ceiling, overlap totals, error counts and consistency with whole-sample predictions.

No R3 execution, fitting, holdout access, database writes or reporting activation occur. Keep the source evidence private. To edit the dashboard, change `template.html` and regenerate `index.html`.

## Interpreting the metrics

Scores at or above the threshold count toward review. The slider has 1 percentage point increments from 1% to 40% and an extra point at 8.07%. Reported rates derive from exact counts. The historical November 9 threshold report uses an earlier run, so its queue counts differ. This dashboard uses a single verified November 27 prediction source for model comparisons and workload figures.

ROC AUC uses trapezoidal integration over all tied score groups. Average precision uses the sum of precision weighted by recall increments. All pooled metrics use the full validation partition. The curves use 101 display points. Score bands keep ties together. The diagonal shows expected random ranking. These are local historical estimates with no asserted Kaggle ranking, causal effect or financial return.

## Dashboard controls and design

The overview uses ten model score groups from lowest to highest. Hover, tap or use the arrow keys to inspect a group. Changing the model also updates the model performance and review views. The income chart switches between shares of labelled applications and shares of recorded difficulties. Other sources combines pensioners, state servants and the four smaller income categories. It includes all labelled applications outside the two largest categories.

Export CSV saves aggregate figures for the current view. The overview export includes income and contract counts, bureau groups and the selected model's score groups. The review export includes all 41 cutoffs and identifies the active cutoff. No applicant records are exported.

The offline file embeds DM Sans from @fontsource-variable/dm-sans and icons from lucide-static. License notices are included in the template and generated HTML. No font server, external script or API connection is required.

## Reading the findings

At a 10% workload ceiling, the two models disagree on 11,595 applications. Boosting alone flags 1,101 events and logistic regression alone flags 980. Switching the entire queue to boosting would cover 121 more historical events while using seven more places. Neither model flags 12,280 of the 19,860 events at this capacity.

A 10% probability cutoff is a different experiment. Boosting flags 64,455 applications there. Its missed-event rates are 54.43% for revolving loans and 38.77% for cash loans. Select **Error analysis → Loan type → Missed event rate** to inspect the denominators.

The profile comparison standardizes the two loan types to a common income distribution using four income categories and 307,456 labelled applications. For each loan type, multiply each within-category event rate by the selected reference weight, then sum. The combined distribution changes the observed gap from 2.86 to 2.98 percentage points. This adjustment cannot account for other differences between the loan types.

The standalone HTML runs without the private source evidence. The source bundle deliberately excludes row-level inputs. The dashboard is an exploratory historical case study. No holdout or competition leaderboard performance is claimed.
