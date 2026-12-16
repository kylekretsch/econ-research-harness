---
name: causal-estimate
description: Estimate a causal effect with a standard applied-micro design (DiD / event study, staggered DiD, IV, RD, panel FE, synthetic control) in Python with pyfixest/linearmodels, or with ML estimators (double ML, causal forest, DR learner) from EconML, writing LaTeX tables and figures to output/. Use when the user asks to estimate, regress, or test a treatment effect.
---

# Causal estimation

Before coding, write in `notes/research_log.md`: estimand, unit, treatment, outcome, identifying assumption, clustering level.

Implement as a pytask task in `src/econ/task_<topic>.py` reading from `data/clean/` and producing files in `output/`
(see `task_analysis.py` for the pattern). Use `econ.config.SEED` for any randomness.

## Design checklists

**DiD / event study** (`pyfixest`)
- `pf.feols("y ~ treat_post | unit+time", data, vcov={"CRV1": "unit"})`
- Event study: `pf.feols("y ~ i(rel_time, ref=-1) | unit+time", ...)` → plot with `.iplot()`; report joint pre-trend test.
- Staggered adoption: also report a robust estimator — `pf.did2s(...)`, `pf.lpdid(...)`, or `pf.event_study(..., estimator="did2s")`.
  Compare to TWFE and explain differences.

**IV** (`pyfixest` `y ~ exog | fe | endog ~ instr`, or `linearmodels.iv.IV2SLS`)
- Report first stage, reduced form, 2SLS; first-stage F (`fit.IV_Diag()` / effective F). Discuss exclusion restriction in prose.

**RD**
- Local linear with triangular kernel; data-driven bandwidth (`rdrobust` Python package if installed). Show binned scatter,
  bandwidth sensitivity (½×, 2×), density test, placebo cutoffs, covariate balance.

**Panel FE / OLS**
- State the comparison that identifies the coefficient. Use `pf.etable([...], type="tex")` for tables.

**Selection on observables with many controls / heterogeneous effects** (`econ.causal_ml`, EconML)
- `fit_causal_ml(df, y=..., t=..., w=[controls], x=[effect modifiers], fe=[...], cluster=..., estimator=...)`;
  `estimator` is `"dml"` (LinearDML), `"causal_forest"` (CausalForestDML, needs `x`) or `"dr"` (LinearDRLearner, binary T, no `fe`).
- Identification is still the design's (unconfoundedness given `w`, or parallel trends after absorbing `fe`); ML only makes
  the nuisance models flexible. Say which.
- Benchmark: with `model_y="linear", model_t="linear"` and only `fe`, `"dml"` must reproduce the pyfixest TWFE estimate.
- Heterogeneity: `res.cate(grid)` gives CATEs with CIs; plot them only over the support of treated units.
- Inference: `"dml"` with `cluster=` gives CRV1 SEs; forest/DR SEs are EconML's and not clustered, so say so in the table note.
  See `src/econ/task_causal_ml.py` for the pattern.

**Few clusters (< ~40)**: add wild cluster bootstrap (`fit.wildboottest(param=..., reps=9999, seed=SEED)`).

## Output
- Tables: `pf.etable(models, type="tex", file=...)` → `output/tables/<name>.tex` (booktabs).
- Figures: matplotlib → `output/figures/<name>.pdf`, labeled axes with units, no chart junk.
- Log the headline estimate, SE, N, clusters in `notes/research_log.md` with the producing file.
