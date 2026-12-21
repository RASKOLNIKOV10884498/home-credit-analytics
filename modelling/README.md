# Home Credit model validation

[Engineering guide](../ENGINEERING.md) · [Model definitions](repro/models.py) · [Preprocessing](repro/preprocess.py) · [Evaluation code](../portfolio/build.py)

## From a loan application to model inputs

The [read-only extractor](extract.py) selects one validated run. Previous decisions and bureau credits must not postdate the application. The extractor recomputes the two historical aggregates with time restrictions and compares them with the warehouse. The joins require one matching row per application.

The candidate list has **127 features** before encoding. It combines 110 application attributes, six dimension attributes, ten history measures and one employment sentinel indicator. Employment duration 365243 is a missing-value code. The pipeline preserves an indicator and removes the artificial duration. Nonpositive annuity and income values become missing.

The target, cohort, identifiers and ingestion lineage are excluded. Gender, family status, education and birth-day offset are reserved for evaluation. Exclusion alone cannot establish fairness.

## How the comparison works

1. [Manifest checks](repro/dataio.py) validate unique identifiers, binary labels, positive counts and the five expected fold sizes. The training partition contains **246,008 applications**, including **19,860 events**. The feature scan restricts the selection to manifest IDs.
2. [Preprocessing](repro/preprocess.py) determines column groups from the outer training population. It uses median imputation with missingness indicators, one-hot encoding up to 20 categories and cross-fitted target encoding above that threshold. Only the logistic model standardises numeric inputs.
3. [Outer-fold scoring](repro/run_oof.py) compares fixed logistic regression and histogram gradient boosting configurations. Three internal stratified folds support isotonic calibration. Each outer validation fold receives predictions from a procedure fitted without its outcomes.
4. [Assembly](repro/assemble_oof.py) validates fold outputs. [Portfolio calculations](repro/port11.py) have a [separate standard-library implementation](repro/port11_independent.py). The [dashboard builder](../portfolio/build.py) groups tied scores when computing pooled ranking metrics.

## Historical out-of-fold results

| Model | ROC AUC | Average precision | Brier score |
| --- | ---: | ---: | ---: |
| Histogram gradient boosting | 0.755080 | 0.239785 | 0.068003 |
| Logistic regression | 0.749504 | 0.230366 | 0.068384 |

Higher ROC AUC and average precision indicate better ranking. Lower Brier scores indicate smaller mean squared probability errors. These are pooled values in the [published snapshot](../portfolio/index.html).

At the 10% workload ceiling, boosting flagged 121 more recorded events using seven additional review slots. The queues disagreed on 11,595 applications. Before changing a review process, examine the cases that switch queues and measure the benefit of intervention. Historical coverage alone cannot establish that benefit.

## What can be verified publicly?

With the [demo dependencies](../demo/requirements.txt) installed, run these checks from the repository root.

```sh
(cd modelling/repro && python -m unittest test_contract)
(cd portfolio && python -m unittest test_build)
```

The tests exercise preprocessing on synthetic inputs, metric definitions, boundary conditions and aggregate consistency. They do not train the full models. The [historical container definition](repro/Dockerfile) and [Linux ARM64 dependency lock](repro/requirements.lock) document the rebuild environment. Exact reproduction requires private partition manifests and source extracts that are excluded from this repository.

The dashboard uses the November 27 out-of-fold rebuild. Its results do not identify the exact source used by the earlier November 9 run. The separate feature-importance study has its own provenance, described in the [dashboard guide](../portfolio/README.md). No sealed holdout or leaderboard performance is claimed.
