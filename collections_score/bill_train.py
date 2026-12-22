"""Train the payment-risk score on the billing history (see bill_features.py).

    python bill_train.py            compare models on 2018-2019 only
    python bill_train.py --final    score 2020-2021 once with the chosen models, and save
Results: out/bill_choose.json, out/bill_results.json, out/bill_model.joblib.
"""
import argparse
import json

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

import bill_features as f
from train import OUT, signed_log

TARGETS = ["missed_next", "serious"]
TOP = 0.20
HALVES = ["2018-01-01", "2018-07-01", "2019-01-01", "2019-07-01", "2020-01-01"]


def models():
    onehot = lambda: OneHotEncoder(handle_unknown="ignore", sparse_output=False, min_frequency=100)  # noqa: E731
    logistic = make_pipeline(
        ColumnTransformer([
            ("n", make_pipeline(SimpleImputer(strategy="median", add_indicator=True),
                                FunctionTransformer(signed_log), StandardScaler()), f.NUMERIC),
            ("c", onehot(), f.CATEGORICAL)]),
        LogisticRegression(max_iter=1000, C=0.3))

    def trees(leaves, rounds):
        return make_pipeline(
            ColumnTransformer([("n", "passthrough", f.NUMERIC), ("c", onehot(), f.CATEGORICAL)]),
            HistGradientBoostingClassifier(learning_rate=0.05, max_iter=rounds, max_leaf_nodes=leaves,
                                           min_samples_leaf=200, l2_regularization=5,
                                           early_stopping=False, random_state=0))
    return {"logistic": logistic, "small trees": trees(12, 200), "large trees": trees(31, 300)}


def complete(r, target):
    """Bills with a known outcome and full time for one before the data ends.

    In the last weeks only quick payers have an outcome, which would flatter the score.
    """
    seen = r.decision + pd.Timedelta(days=f.OUTCOME_DAYS) <= pd.Timestamp(f.LAST_DAY)
    return r[seen & r[target].notna()]


def split(r, target, start, end):
    """Train only on bills whose outcome was already known when the test began."""
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    r = complete(r, target)
    return (r[r.decision + pd.Timedelta(days=f.OUTCOME_DAYS) < start],
            r[(r.decision >= start) & (r.decision < end)])


def fit_score(model, train, test, target):
    return model.fit(train[f.FEATURES], train[target]).predict_proba(test[f.FEATURES])[:, 1]


def top_mask(day, score):
    """The first 20% of each week's list when worked in this order."""
    t = pd.DataFrame({"day": np.asarray(day), "s": np.asarray(score, float)})
    t["tie"] = np.random.default_rng(0).random(len(t))
    t = t.sort_values(["day", "s", "tie"], ascending=[True, False, True])
    n = t.groupby("day").s.transform("size")
    return (t.groupby("day").cumcount() + 1 <= np.ceil(TOP * n)).sort_index().to_numpy()


def orders(test, p):
    """Ways to order the list, including the simple ones that need no model."""
    history = test.missed_12.fillna(test.missed_12.mean()).to_numpy(float)
    money = test.due.to_numpy(float)
    return {"model": p, "model x amount": p * money, "largest first": money,
            "past missers first": history, "past missed share x amount": history * money}


def evaluate(test, p, target):
    y, money = test[target].to_numpy(float), test.due.to_numpy(float)
    res = {"bills": len(test), "bad": int(y.sum()), "actual_rate": float(y.mean()),
           "predicted_rate": float(p.mean())}
    for k, s in orders(test, p).items():
        m = top_mask(test.day, s)
        res[k] = {"auc": float(roc_auc_score(y, s)), "bills_found_top20": float(y[m].sum() / y.sum()),
                  "dollars_found_top20": float((y * money)[m].sum() / (y * money).sum())}
    return res


def intervals(test, p, target, rounds=300):
    """95% ranges, resampling whole payers; each order's weekly picks stay as made."""
    y, money = test[target].to_numpy(float), test.due.to_numpy(float)
    o = orders(test, p)
    top = {k: top_mask(test.day, s) for k, s in o.items()}
    code, names = pd.factorize(test.payer)
    rng, got = np.random.default_rng(1), []
    for _ in range(rounds):
        w = np.bincount(rng.integers(0, len(names), len(names)), minlength=len(names))[code]
        bills = {k: (w * y)[m].sum() / (w * y).sum() for k, m in top.items()}
        cash = {k: (w * y * money)[m].sum() / (w * y * money).sum() for k, m in top.items()}
        got.append((roc_auc_score(y, p, sample_weight=w),
                    bills["model"] - bills["past missers first"],
                    cash["model x amount"] - cash["largest first"],
                    cash["model x amount"] - cash["past missed share x amount"]))
    lo, hi = np.percentile(got, [2.5, 97.5], axis=0)
    keys = ["auc", "bills: model - past missers first", "dollars: model x amount - largest first",
            "dollars: model x amount - past missed share x amount"]
    return {k: [float(a), float(b)] for k, a, b in zip(keys, lo, hi)}


def deciles(y, p):
    q = pd.qcut(pd.Series(p).rank(method="first"), 10, labels=False)
    g = pd.DataFrame({"q": q, "p": p, "y": np.asarray(y, float)}).groupby("q")
    return g.agg(predicted=("p", "mean"), actual=("y", "mean")).round(4).to_dict("records")


def show(x):
    print(f"  {x['bills']} bills, {x['bad']} bad, rate {x['actual_rate']:.3f} predicted {x['predicted_rate']:.3f}")
    for k, v in x.items():
        if isinstance(v, dict) and "auc" in v:
            print(f"    {k:28}", {a: round(b, 3) for a, b in v.items()})


def choose(r):
    res = {}
    for target in TARGETS:
        res[target] = {}
        for name, model in models().items():
            folds = []
            for a, b in zip(HALVES, HALVES[1:]):
                tr, te = split(r, target, a, b)
                folds.append(evaluate(te, fit_score(model, tr, te, target), target))
            res[target][name] = folds
            print(target, name, "AUC", [round(x["model"]["auc"], 3) for x in folds], "dollars",
                  [round(x["model x amount"]["dollars_found_top20"], 3) for x in folds], flush=True)
        show(folds[-1])
    best = {t: max(v, key=lambda k: np.mean([x["model"]["auc"] for x in v[k]])) for t, v in res.items()}
    (OUT / "bill_choose.json").write_text(json.dumps({"chosen": best, "folds": res}, indent=1))
    print("chosen:", best)


def final(r):
    best = json.loads((OUT / "bill_choose.json").read_text())["chosen"]
    res, saved = {}, {}
    for target in TARGETS:
        tr, te = split(r, target, "2020-01-01", "2022-01-01")
        p = fit_score(models()[best[target]], tr, te, target)
        res[target] = {}
        for k, m in {"all 2020-2021": te.decision > "2019", "Jan-Mar 2020": te.decision < "2020-04-01",
                     "Apr 2020-Dec 2021": te.decision >= "2020-04-01"}.items():
            m = m.to_numpy()
            x = evaluate(te[m], p[m], target)
            print(f"\n{target}, {best[target]}, {k}")
            show(x)
            x |= {"ranges": intervals(te[m], p[m], target), "deciles": deciles(te[target][m], p[m])}
            print("    ranges", {a: [round(z, 3) for z in b] for a, b in x["ranges"].items()})
            print("    deciles", [(d["predicted"], d["actual"]) for d in x["deciles"]], flush=True)
            res[target][k] = x
        known = complete(r, target)
        saved[target] = models()[best[target]].fit(known[f.FEATURES], known[target])
    (OUT / "bill_results.json").write_text(json.dumps(res, indent=1))
    joblib.dump({"models": saved, "features": f.FEATURES, "trained_to": str(known.decision.max().date())},
                OUT / "bill_model.joblib")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--final", action="store_true")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    table = OUT / "late_bills.pkl"
    if a.final:
        final(pd.read_pickle(table))
    else:
        late = f.late_bills(f.build(f.load()))
        late.to_pickle(table)
        y = late.decision.dt.year
        print(late.groupby(y).agg(late=("due", "size"), missed=("missed_next", "mean"),
                                  serious_known=("serious", lambda x: x.notna().mean()),
                                  serious=("serious", "mean"), left_owing=("left_owing", "mean")).round(3).to_string())
        choose(late)
