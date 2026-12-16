"""Machine-learning causal estimators from EconML (DML, causal forest, doubly robust learner) behind one call.

    from econ.causal_ml import fit_causal_ml, causal_ml_table
    dml = fit_causal_ml(df, y="y", t="treat_post", fe=["state", "year"], cluster="state", estimator="dml")
    cf = fit_causal_ml(df, y="y", t="treat_post", x=["year"], fe=["state", "year"], cluster="state",
                       estimator="causal_forest")
    print(dml.summary())
    Path("output/tables/causal_ml.tex").write_text(causal_ml_table([dml, cf]))

Conventions (see CLAUDE.md):
- `fe` columns are absorbed before EconML sees the data: the outcome, the treatment and the `w` controls are
  demeaned by every fixed effect (alternating projections, as in pyfixest). One-hot FE dummies would not work, because
  cross-fitting grouped by `cluster` holds whole units out, so a held-out unit's dummy is never estimated.
  With `model_y="linear", model_t="linear"`, no `w`, no `x`, and the unit FE nested in `cluster` (as in the example),
  the "dml" estimate and its CRV1 SE equal pyfixest's TWFE (Frisch-Waugh-Lovell). Otherwise fold-specific intercepts
  in cross-fitting make them differ slightly.
  Effect modifiers `x` are not demeaned. The "dr" estimator needs a discrete treatment, which demeaning would destroy,
  so it does not take `fe`: put unit-level covariates in `w` instead.
- `cluster` is used two ways: cross-fitting folds never split a cluster (GroupKFold), and, for "dml", the reported
  SE is cluster-robust: CRV1 from the final-stage residuals, with pyfixest's small-sample correction
  (absorbed FE counted unless nested in the cluster).
  EconML's own SEs for "causal_forest" and "dr" are not cluster-robust; the result says so in `se_type`.
- Randomness (cross-fitting folds, forests) is seeded with `econ.config.SEED` unless `seed` is given.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import pandas as pd
from scipy import stats

from econ.config import SEED

Estimator = Literal["dml", "causal_forest", "dr"]

ESTIMATOR_LABELS: dict[str, str] = {
    "dml": "Linear DML",
    "causal_forest": "Causal forest DML",
    "dr": "Linear DR learner",
}


@dataclass
class CausalMLResult:
    """Average treatment effect from an EconML estimator, plus the fitted model for CATE work."""

    estimator: str
    ate: float
    se: float
    ci_low: float
    ci_high: float
    n_obs: int
    n_clusters: int | None
    se_type: str
    model: Any = field(repr=False)
    x_cols: list[str] = field(default_factory=list, repr=False)

    @property
    def label(self) -> str:
        return ESTIMATOR_LABELS.get(self.estimator, self.estimator)

    @property
    def pvalue(self) -> float:
        return float(2 * stats.norm.sf(abs(self.ate / self.se))) if self.se > 0 else float("nan")

    def summary(self) -> str:
        clusters = f", {self.n_clusters} clusters" if self.n_clusters else ""
        return (
            f"{self.label}: ATE = {self.ate:.3f} (SE {self.se:.3f}, {self.se_type}), "
            f"95% CI [{self.ci_low:.3f}, {self.ci_high:.3f}], N = {self.n_obs:,}{clusters}"
        )

    def cate(self, df: pd.DataFrame, alpha: float = 0.05) -> pd.DataFrame:
        """Conditional effects at the rows of `df` (needs the `x` columns): point estimate and (1 - alpha) interval."""
        if not self.x_cols:
            raise ValueError("this model was fit without x columns, so its effect is constant: use .ate")
        X = df[self.x_cols].to_numpy(dtype=float)
        inf = self.model.effect_inference(X)
        lo, hi = inf.conf_int(alpha=alpha)
        return pd.DataFrame(
            {"cate": np.ravel(inf.point_estimate), "se": np.ravel(inf.stderr), "ci_low": np.ravel(lo), "ci_high": np.ravel(hi)},
            index=df.index,
        )


def _make_estimator(estimator: Estimator, *, discrete_treatment: bool, model_y, model_t, cv: int, seed: int, **kwargs):
    from econml.dml import CausalForestDML, LinearDML
    from econml.dr import LinearDRLearner

    if estimator == "dml":
        return LinearDML(
            model_y=model_y, model_t=model_t, discrete_treatment=discrete_treatment, cv=cv, random_state=seed, **kwargs
        )
    if estimator == "causal_forest":
        return CausalForestDML(
            model_y=model_y, model_t=model_t, discrete_treatment=discrete_treatment, cv=cv, random_state=seed, **kwargs
        )
    if estimator == "dr":
        if not discrete_treatment:
            raise ValueError("the DR learner needs a discrete treatment")
        return LinearDRLearner(model_regression=model_y, model_propensity=model_t, cv=cv, random_state=seed, **kwargs)
    raise ValueError(f"unknown estimator {estimator!r}; choose one of {sorted(ESTIMATOR_LABELS)}")


def demean(values: np.ndarray, fe_codes: list[np.ndarray], tol: float = 1e-10, max_iter: int = 10_000) -> np.ndarray:
    """Remove every fixed effect from each column of `values` by alternating projections (exact in one pass if balanced)."""
    out = np.asarray(values, dtype=float).copy()
    if out.ndim == 1:
        out = out[:, None]
    for _ in range(max_iter):
        before = out.copy()
        for codes in fe_codes:
            sums = np.zeros((codes.max() + 1, out.shape[1]))
            np.add.at(sums, codes, out)
            out -= (sums / np.bincount(codes)[:, None])[codes]
        if np.max(np.abs(out - before)) < tol:
            return out
    raise RuntimeError("fixed-effect demeaning did not converge")


def _absorbed_df(fe_codes: list[np.ndarray], cluster: np.ndarray) -> int:
    """Degrees of freedom used by absorbed FE, counted as pyfixest does.

    One for the intercept, plus levels - 1 for each FE not nested in the cluster.
    """
    clust = pd.factorize(cluster)[0]
    nested = [pd.Series(clust).groupby(codes).nunique().max() == 1 for codes in fe_codes]
    return 1 + sum(int(codes.max()) for codes, is_nested in zip(fe_codes, nested) if not is_nested)


def _crv1_ate(est, cluster: np.ndarray, has_x: bool, k_fe: int = 0) -> tuple[float, float]:
    """ATE and its cluster-robust (CRV1) SE from LinearDML's final stage: Y_res = (T_res * [1, X]) @ beta + u."""
    y_res, t_res, X, _ = est.residuals_
    y_res = np.ravel(y_res)
    t_res = np.asarray(t_res, dtype=float).reshape(len(y_res), -1)
    if t_res.shape[1] != 1:
        raise ValueError("clustered SEs are implemented for a single (or binary) treatment only")
    phi = np.ones((len(y_res), 1)) if not has_x else np.column_stack([np.ones(len(y_res)), np.asarray(X, dtype=float)])
    Z = t_res * phi
    bread = np.linalg.inv(Z.T @ Z)
    beta = bread @ Z.T @ y_res
    u = y_res - Z @ beta
    codes = pd.factorize(cluster)[0]
    scores = np.zeros((codes.max() + 1, Z.shape[1]))
    np.add.at(scores, codes, Z * u[:, None])
    n, k, g = Z.shape[0], Z.shape[1], scores.shape[0]
    vcov = bread @ (scores.T @ scores) @ bread * (g / (g - 1)) * ((n - 1) / (n - k - k_fe))
    grad = phi.mean(axis=0)
    return float(grad @ beta), float(np.sqrt(grad @ vcov @ grad))


def fit_causal_ml(
    df: pd.DataFrame,
    *,
    y: str,
    t: str,
    x: list[str] | None = None,
    w: list[str] | None = None,
    fe: list[str] | None = None,
    cluster: str | None = None,
    estimator: Estimator = "dml",
    discrete_treatment: bool | None = None,
    model_y: Any = "auto",
    model_t: Any = "auto",
    cv: int = 5,
    alpha: float = 0.05,
    seed: int = SEED,
    **kwargs,
) -> CausalMLResult:
    """Fit an EconML estimator and return the ATE with its SE and CI.

    y, t       outcome and treatment columns.
    x          effect modifiers: the CATE is a function of these ("causal_forest" needs at least one).
    w          other controls, used only in the nuisance (first-stage) models.
    fe         categorical columns to absorb (demeaned out of y, t and w); not for "dr".
    cluster    grouping column: grouped cross-fitting, and CRV1 SEs for "dml".
    estimator  "dml" (econml LinearDML), "causal_forest" (CausalForestDML) or "dr" (LinearDRLearner).
    discrete_treatment  default: True for "dr", False otherwise (a binary treatment then gets a partially linear model).
    model_y, model_t    nuisance models: an sklearn estimator or an EconML name ("auto", "linear", "forest", "gbf", ...).
                        For "dr" they are the outcome-regression and propensity models.
    Extra keyword arguments go to the EconML constructor (e.g. n_estimators for the causal forest).
    """
    x, w, fe = list(x or []), list(w or []), list(fe or [])
    if estimator == "causal_forest" and not x:
        raise ValueError("the causal forest needs at least one effect modifier in `x`")
    if discrete_treatment is None:
        discrete_treatment = estimator == "dr"
    if fe and discrete_treatment:
        raise ValueError("`fe` demeans the treatment, so it cannot be combined with a discrete treatment or the DR learner")

    cols = [y, t, *x, *w, *fe] + ([cluster] if cluster else [])
    missing = [c for c in dict.fromkeys(cols) if c not in df.columns]
    if missing:
        raise KeyError(f"columns not in data: {missing}")
    data = df[list(dict.fromkeys(cols))]
    n_dropped = int(data.isna().any(axis=1).sum())
    if n_dropped:
        warnings.warn(f"dropping {n_dropped} rows with missing values in the model columns", stacklevel=2)
        data = data.dropna()

    Y = data[y].to_numpy(dtype=float)
    T = data[t].to_numpy()
    if not discrete_treatment:
        T = T.astype(float)
    X = data[x].to_numpy(dtype=float) if x else None
    W = data[w].to_numpy(dtype=float) if w else None
    codes = [pd.factorize(data[c])[0] for c in fe]
    if fe:
        Y = demean(Y, codes)[:, 0]
        T = demean(T, codes)[:, 0]
        W = demean(W, codes) if W is not None else None
    groups = data[cluster].to_numpy() if cluster else None

    est = _make_estimator(
        estimator, discrete_treatment=discrete_treatment, model_y=model_y, model_t=model_t, cv=cv, seed=seed, **kwargs
    )
    est.fit(Y, T, X=X, W=W, groups=groups, cache_values=True)

    n_clusters = int(pd.Series(groups).nunique()) if cluster else None
    if estimator == "dml" and cluster and est.featurizer is None:
        ate, se = _crv1_ate(est, groups, has_x=bool(x), k_fe=_absorbed_df(codes, groups) if fe else 0)
        se_type = f"CRV1 by {cluster}"
    else:
        inf = est.ate_inference(X) if x else est.ate_inference()
        ate, se = float(np.ravel(inf.mean_point)[0]), float(np.ravel(inf.stderr_mean)[0])
        se_type = "EconML default (not clustered)" if cluster else "EconML default"
        if cluster:
            warnings.warn(
                f"{ESTIMATOR_LABELS[estimator]} SEs from EconML are not cluster-robust; folds are grouped by {cluster}, "
                "but treat the SE as a lower bound or bootstrap by cluster",
                stacklevel=2,
            )
    z = stats.norm.ppf(1 - alpha / 2)
    return CausalMLResult(
        estimator=estimator,
        ate=ate,
        se=se,
        ci_low=ate - z * se,
        ci_high=ate + z * se,
        n_obs=len(data),
        n_clusters=n_clusters,
        se_type=se_type,
        model=est,
        x_cols=x,
    )


def causal_ml_table(results: list[CausalMLResult], *, heads: list[str] | None = None, notes: str = "") -> str:
    """Booktabs LaTeX table in the same threeparttable layout as pf.etable output: ATE, (SE), 95% CI, N, clusters, SE type."""
    heads = heads or [r.label for r in results]
    if len(heads) != len(results):
        raise ValueError("need one head per result")

    def row(label: str, cells: list[str]) -> str:
        return " & ".join([label, *cells]) + r" \\"

    stars = [("***" if r.pvalue < 0.01 else "**" if r.pvalue < 0.05 else "*" if r.pvalue < 0.1 else "") for r in results]
    lines = [
        r"\begin{threeparttable}",
        r"\begin{tabular}{l" + "c" * len(results) + "}",
        r"\toprule",
        row("", heads),
        row("", [f"({i + 1})" for i in range(len(results))]),
        r"\midrule",
        row("ATE", [f"{r.ate:.3f}{s}" for r, s in zip(results, stars)]),
        row("", [f"({r.se:.3f})" for r in results]),
        row("95\\% CI", [f"[{r.ci_low:.3f}, {r.ci_high:.3f}]" for r in results]),
        r"\midrule",
        row("Observations", [f"{r.n_obs:,}" for r in results]),
        row("Clusters", [str(r.n_clusters) if r.n_clusters else "--" for r in results]),
        row("Standard errors", [r.se_type.replace("_", r"\_") for r in results]),
        r"\bottomrule",
        r"\end{tabular}",
        r"\noindent\begin{minipage}{\linewidth}\smallskip\footnotesize",
        (notes + " " if notes else "") + r"* p$<$0.1, ** p$<$0.05, *** p$<$0.01.\end{minipage}",
        r"\end{threeparttable}",
    ]
    return "\n".join(lines) + "\n"
