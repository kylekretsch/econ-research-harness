import numpy as np
import pandas as pd
import pytest

pytest.importorskip("econml")

from econ.causal_ml import causal_ml_table, demean, fit_causal_ml  # noqa: E402
from econ.config import RAW, SEED  # noqa: E402

EXAMPLE = RAW / "example" / "example_panel.csv"


@pytest.fixture(scope="module")
def cross_section() -> pd.DataFrame:
    """Confounded binary treatment; effect 1 + x, so the true ATE is 1 (x has mean 0)."""
    rng = np.random.default_rng(SEED)
    n = 3000
    w = rng.normal(size=n)
    x = rng.normal(size=n)
    t = rng.binomial(1, 1 / (1 + np.exp(-w)))
    y = 0.5 + (1 + x) * t + 2 * w + rng.normal(size=n)
    return pd.DataFrame({"y": y, "t": t, "x": x, "w": w, "g": np.arange(n) // 30})


@pytest.fixture(scope="module")
def panel() -> pd.DataFrame:
    """The example panel, built with the same rule as task_clean.py (pandas instead of DuckDB)."""
    raw = pd.read_csv(EXAMPLE)
    return raw.assign(treat_post=((raw.first_treat > 0) & (raw.year >= raw.first_treat)).astype(int))


def twfe(df: pd.DataFrame) -> float:
    codes = [pd.factorize(df[c])[0] for c in ("state", "year")]
    yt = demean(df[["y", "treat_post"]].to_numpy(), codes)
    return float(yt[:, 0] @ yt[:, 1] / (yt[:, 1] @ yt[:, 1]))


def test_demean_removes_group_means():
    rng = np.random.default_rng(SEED)
    df = pd.DataFrame({"a": rng.integers(0, 7, 500), "b": rng.integers(0, 5, 500), "v": rng.normal(size=500)})
    codes = [pd.factorize(df[c])[0] for c in ("a", "b")]
    out = demean(df["v"].to_numpy(), codes)[:, 0]
    for c in ("a", "b"):
        assert np.abs(pd.Series(out).groupby(df[c].to_numpy()).mean()).max() < 1e-8


def test_dml_with_fe_reproduces_twfe(panel):
    res = fit_causal_ml(panel, y="y", t="treat_post", fe=["state", "year"], cluster="state",
                        estimator="dml", model_y="linear", model_t="linear")
    assert res.ate == pytest.approx(twfe(panel), abs=1e-3)
    assert res.se_type == "CRV1 by state" and res.n_clusters == 50 and res.n_obs == len(panel)
    assert abs(res.ate - 2.0) < 3 * res.se  # true effect in the synthetic data


def test_dml_matches_pyfixest_twfe_and_crv1_se(panel):
    pf = pytest.importorskip("pyfixest")
    df = panel.assign(region=panel.state.str[1].astype(int))
    for fe, cluster in [(["state", "year"], "state"), (["state"], "state"), (["state", "year"], "region")]:
        ref = pf.feols(f"y ~ treat_post | {'+'.join(fe)}", data=df, vcov={"CRV1": cluster})
        res = fit_causal_ml(df, y="y", t="treat_post", fe=fe, cluster=cluster, model_y="linear", model_t="linear")
        assert res.ate == pytest.approx(ref.coef()["treat_post"], abs=1e-10)
        assert res.se == pytest.approx(ref.se()["treat_post"], rel=1e-8)


def test_crv1_with_singleton_clusters_matches_econml_robust_se(cross_section):
    df = cross_section.assign(row=np.arange(len(cross_section)))
    res = fit_causal_ml(df, y="y", t="t", w=["w"], cluster="row", estimator="dml", model_y="linear", model_t="linear")
    econml_se = float(np.ravel(res.model.ate_inference().stderr_mean)[0])
    assert res.se == pytest.approx(econml_se, rel=0.01)


def test_dml_with_effect_modifier(cross_section):
    res = fit_causal_ml(cross_section, y="y", t="t", x=["x"], w=["w"], cluster="g", estimator="dml")
    assert abs(res.ate - 1.0) < 3 * res.se
    slope = res.model.coef_.ravel()[0]
    assert slope == pytest.approx(1.0, abs=0.2)


def test_dr_learner_recovers_ate(cross_section):
    res = fit_causal_ml(cross_section, y="y", t="t", x=["x"], w=["w"], estimator="dr")
    assert abs(res.ate - 1.0) < 3 * res.se
    assert res.se_type == "EconML default"


def test_causal_forest_cate(cross_section):
    with pytest.warns(UserWarning, match="not cluster-robust"):
        res = fit_causal_ml(cross_section, y="y", t="t", x=["x"], w=["w"], cluster="g",
                            estimator="causal_forest", n_estimators=200)
    assert abs(res.ate - 1.0) < 0.3
    grid = pd.DataFrame({"x": [-1.0, 0.0, 1.0]})
    cate = res.cate(grid)
    assert list(cate.columns) == ["cate", "se", "ci_low", "ci_high"]
    assert cate.cate.is_monotonic_increasing  # effect is 1 + x
    assert (cate.ci_low <= cate.cate).all() and (cate.cate <= cate.ci_high).all()


def test_input_errors(cross_section):
    with pytest.raises(ValueError, match="effect modifier"):
        fit_causal_ml(cross_section, y="y", t="t", estimator="causal_forest")
    with pytest.raises(ValueError, match="discrete treatment"):
        fit_causal_ml(cross_section, y="y", t="t", fe=["g"], estimator="dr")
    with pytest.raises(KeyError):
        fit_causal_ml(cross_section, y="y", t="nope")
    with pytest.raises(ValueError, match="unknown estimator"):
        fit_causal_ml(cross_section, y="y", t="t", estimator="lasso")


def test_table(panel):
    res = fit_causal_ml(panel, y="y", t="treat_post", fe=["state", "year"], cluster="state",
                        estimator="dml", model_y="linear", model_t="linear")
    tex = causal_ml_table([res], notes="Example.")
    assert r"\toprule" in tex and r"\bottomrule" in tex
    assert f"{res.ate:.3f}" in tex and "CRV1 by state" in tex and "1,050" in tex
