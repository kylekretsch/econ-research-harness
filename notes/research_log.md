# Research log

Append a dated entry each session: question, decisions, results (with producing file), dead ends, next steps.

## 2026-10-27 — Harness set up
- Example pipeline: synthetic staggered DiD (true effect 2.0) → `src/econ/task_analysis.py` → `output/tables/did_main.tex`.

## 2026-12-16 — EconML estimators added
- New helper `src/econ/causal_ml.py` (`fit_causal_ml`, `causal_ml_table`) wrapping EconML LinearDML, CausalForestDML and
  LinearDRLearner; example task `src/econ/task_causal_ml.py` → `output/tables/causal_ml.tex`, `output/figures/cate_by_year.pdf`.
- Decision: absorb FE by demeaning, not dummies. With dummies, cross-fitting grouped by state never estimates a held-out
  state's FE; that gave 1.840 (SE 0.590) instead of the TWFE 1.933.
- Check (`pytask` + `pytest`, pyfixest 0.70.1, econml 0.17.1, Python 3.13): `output/tables/causal_ml.tex` gives linear DML
  1.933 (CRV1 SE 0.129), identical to pyfixest TWFE to machine precision (`tests/test_causal_ml.py`); causal forest by year
  1.931 (EconML SE 0.506, unclustered).
- Found: under pyfixest 0.70.1 the committed `did_main.tex` / `numbers.tex` TWFE SE becomes 0.129 (committed: 0.128).
  `task_analysis.py` is unchanged; the newer pyfixest appears to count the year FE in its small-sample correction. Not regenerated in this change.
