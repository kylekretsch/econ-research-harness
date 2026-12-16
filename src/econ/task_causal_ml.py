"""Example EconML estimates on the DiD panel: Linear DML (should match TWFE) and a causal forest for effects by year."""

from pathlib import Path
from typing import Annotated

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from pytask import Product

from econ.causal_ml import causal_ml_table, fit_causal_ml
from econ.config import CLEAN, FIGURES, SEED, TABLES


def task_causal_ml_example(
    src: Path = CLEAN / "panel.parquet",
    table: Annotated[Path, Product] = TABLES / "causal_ml.tex",
    figure: Annotated[Path, Product] = FIGURES / "cate_by_year.pdf",
) -> None:
    df = pd.read_parquet(src)
    common = dict(y="y", t="treat_post", fe=["state", "year"], cluster="state", seed=SEED)

    # Linear first stages + absorbed state and year FE: Frisch-Waugh-Lovell says this reproduces TWFE and its CRV1 SE.
    dml = fit_causal_ml(df, estimator="dml", model_y="linear", model_t="linear", **common)
    # Causal forest: lets the effect vary with calendar year. Its SEs are EconML's (not clustered); see the table note.
    forest = fit_causal_ml(df, estimator="causal_forest", x=["year"], n_estimators=400, **common)

    table.write_text(
        causal_ml_table(
            [dml, forest],
            heads=["Linear DML", "Causal forest DML"],
            notes=(
                "State and year fixed effects absorbed by demeaning before estimation; cross-fitting folds grouped by state. "
                "Column 1 reproduces the TWFE estimate in did\\_main.tex; SEs clustered by state. "
                "Column 2: SEs from EconML, not clustered; the effect may vary with calendar year "
                "and the ATE averages over all state-years."
            ),
        )
    )

    # Plot the forest's CATE only over years in which some state is treated; elsewhere it would be extrapolation.
    years = pd.DataFrame({"year": sorted(df.loc[df.treat_post == 1, "year"].unique())})
    cate = forest.cate(years).assign(year=years.year)
    fig, ax = plt.subplots(figsize=(6, 3.5))
    ax.errorbar(cate.year, cate.cate, yerr=[cate.cate - cate.ci_low, cate.ci_high - cate.cate], fmt="o", capsize=3)
    ax.axhline(dml.ate, color="grey", ls="--", lw=0.8, label="Linear DML ATE")
    ax.set_xlabel("Calendar year")
    ax.set_ylabel("Effect on y")
    ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(figure)
