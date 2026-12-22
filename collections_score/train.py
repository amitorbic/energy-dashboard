"""Train the payment-risk score and test it on later years.

    python train.py            build the table, choose a model, test, save
Model choice uses 2018-2019 only. 2020-2021 is scored once, at the end.
Results: out/results.json. Model: out/model.joblib.
"""
import datetime as dt
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

import features as f

OUT = Path(__file__).parent / "out"
TOP = 0.20          # share of each week's list a small team works first


def day(s):
    return dt.date.fromisoformat(s).toordinal()


def signed_log(x):
    return np.sign(x) * np.log1p(np.abs(x))


def models():
    onehot = OneHotEncoder(handle_unknown="ignore", sparse_output=False)
    logistic = make_pipeline(
        ColumnTransformer([
            ("n", make_pipeline(SimpleImputer(strategy="median", add_indicator=True),
                                FunctionTransformer(signed_log), StandardScaler()), f.NUMERIC),
            ("c", onehot, f.CATEGORICAL)]),
        LogisticRegression(max_iter=2000, C=0.3))
    trees = make_pipeline(
        ColumnTransformer([("n", "passthrough", f.NUMERIC), ("c", onehot, f.CATEGORICAL)]),
        HistGradientBoostingClassifier(
            learning_rate=0.04, max_iter=200, max_leaf_nodes=12, min_samples_leaf=80,
            l2_regularization=5, early_stopping=False, random_state=0))
    return {"logistic": logistic, "trees": trees}


def split(r, start, end):
    """Train only on bills whose outcome was already known when the test began."""
    known = r[r.unpaid.notna()]
    train = known[known.day + f.WIN[1] < day(start)]
    test = known[(known.day >= day(start)) & (known.day < day(end))]
    return train, test


def fit_score(model, train, test):
    model.fit(train[f.FEATURES], train.unpaid)
    return model.predict_proba(test[f.FEATURES])[:, 1]


def capture(test, score, weight=None):
    """Share of the unpaid bills (or dollars) found in the top 20% of each week."""
    t = pd.DataFrame({"day": test.day.to_numpy(), "s": np.asarray(score, float),
                      "y": test.unpaid.to_numpy()})
    t["w"] = t.y * (1 if weight is None else np.asarray(weight, float))
    t["tie"] = np.random.default_rng(0).random(len(t))
    t = t.sort_values(["day", "s", "tie"], ascending=[True, False, True])
    rank = t.groupby("day").cumcount() + 1
    n = t.groupby("day").s.transform("size")
    return float(t.w[rank <= np.ceil(TOP * n)].sum() / t.w.sum())


def evaluate(test, p):
    money = test.past_due.clip(lower=0).to_numpy()
    lists = {"model": p, "oldest first": test.dpd, "largest first": money,
             "past non-payers first": test.unpaid_rate_1y.fillna(-1)}
    res = {"bills": len(test), "unpaid": int(test.unpaid.sum()),
           "actual_rate": float(test.unpaid.mean()), "predicted_rate": float(np.mean(p))}
    for k, s in lists.items():
        res[k] = {"auc": float(roc_auc_score(test.unpaid, s)),
                  "bills_found_top20": capture(test, s),
                  "dollars_found_top20": capture(test, s, money)}
    res["model x amount"] = {"bills_found_top20": capture(test, p * money),
                             "dollars_found_top20": capture(test, p * money, money)}
    return res


def intervals(test, p, rounds=400):
    """95% ranges, resampling whole accounts so repeat customers count once."""
    rng = np.random.default_rng(1)
    t = test.reset_index(drop=True)
    groups = [g.to_numpy() for _, g in t.groupby("account").groups.items()]
    money = t.past_due.clip(lower=0).to_numpy()
    got = []
    for _ in range(rounds):
        ix = np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))])
        s, m, q = t.iloc[ix], money[ix], p[ix]
        got.append((roc_auc_score(s.unpaid, q),
                    capture(s, q) - capture(s, m),
                    capture(s, q * m, m) - capture(s, m, m)))
    lo, hi = np.percentile(got, [2.5, 97.5], axis=0)
    keys = ["auc", "bills_found_vs_largest", "dollars_found_vs_largest"]
    return {k: [float(a), float(b)] for k, a, b in zip(keys, lo, hi)}


def deciles(test, p):
    q = pd.qcut(pd.Series(p).rank(method="first"), 10, labels=False)
    g = pd.DataFrame({"q": q, "p": p, "y": test.unpaid.to_numpy()}).groupby("q")
    return g.agg(predicted=("p", "mean"), actual=("y", "mean")).round(4).to_dict("records")


def main():
    OUT.mkdir(exist_ok=True)
    r = f.build(f.load())
    r.to_pickle(OUT / "bills.pkl")
    res = {"bills": len(r), "accounts": int(r.account.nunique()), "choose": {}, "test": {}}

    halves = ["2018-01-01", "2018-07-01", "2019-01-01", "2019-07-01", "2020-01-01"]
    for name, model in models().items():
        res["choose"][name] = [evaluate(te, fit_score(model, tr, te))
                               for tr, te in (split(r, a, b) for a, b in zip(halves, halves[1:]))]
    best = max(res["choose"], key=lambda k: np.mean([x["model"]["auc"] for x in res["choose"][k]]))
    res["chosen"] = best

    train, test = split(r, "2020-01-01", "2022-01-01")
    p = fit_score(models()[best], train, test)
    cut = test.day.to_numpy() < day("2020-04-01")
    periods = {"all 2020-2021": np.ones(len(test), bool), "Jan-Mar 2020": cut, "Apr 2020-Dec 2021": ~cut}
    for k, m in periods.items():
        res["test"][k] = evaluate(test[m], p[m]) | {"ranges": intervals(test[m], p[m]),
                                                    "deciles": deciles(test[m], p[m])}

    # what a live product would do: refit every quarter on what is known by then
    qs = [f"{y}-{m:02d}-01" for y in (2020, 2021) for m in (1, 4, 7, 10)] + ["2022-01-01"]
    parts = []
    for a, b in zip(qs, qs[1:]):
        tr, te = split(r, a, b)
        parts.append((te, fit_score(models()[best], tr, te)))
    te, q = pd.concat([x for x, _ in parts]), np.concatenate([x for _, x in parts])
    res["test"]["all 2020-2021, refit quarterly"] = evaluate(te, q) | {
        "ranges": intervals(te, q), "deciles": deciles(te, q)}

    known = r[r.unpaid.notna()]
    final = models()[best].fit(known[f.FEATURES], known.unpaid)
    joblib.dump({"model": final, "features": f.FEATURES, "trained_to": int(known.day.max())},
                OUT / "model.joblib")
    (OUT / "results.json").write_text(json.dumps(res, indent=1))

    for name, folds in res["choose"].items():
        print("choose", name, [round(x["model"]["auc"], 3) for x in folds])
    print("chosen:", best)
    for k, x in res["test"].items():
        print(f"\n{k}: {x['bills']} bills, {x['unpaid']} unpaid, "
              f"rate {x['actual_rate']:.3f} predicted {x['predicted_rate']:.3f}")
        for m, v in x.items():
            if isinstance(v, dict) and "bills_found_top20" in v:
                print(f"  {m:22}", {a: round(b, 3) for a, b in v.items()})
        print("  ranges", {a: [round(z, 3) for z in b] for a, b in x["ranges"].items()})
        print("  deciles", [(d["predicted"], d["actual"]) for d in x["deciles"]])


if __name__ == "__main__":
    main()
