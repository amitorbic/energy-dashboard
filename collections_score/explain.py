"""What drives the score, and does it help on small bills? (2018-2019 only)"""
import pandas as pd
from sklearn.inspection import permutation_importance
from sklearn.metrics import roc_auc_score

import features as f
import train as t

r = pd.read_pickle(t.OUT / "bills.pkl")
drop, size = [], []
for a, b in [("2018-01-01", "2018-07-01"), ("2018-07-01", "2019-01-01"),
             ("2019-01-01", "2019-07-01"), ("2019-07-01", "2020-01-01")]:
    tr, te = t.split(r, a, b)
    m = t.models()["trees"]
    p = t.fit_score(m, tr, te)
    imp = permutation_importance(m, te[f.FEATURES], te.unpaid, scoring="roc_auc",
                                 n_repeats=5, random_state=0)
    drop.append(pd.Series(imp.importances_mean, f.FEATURES))
    for name, k in {"small (<= $150)": te.past_due <= 150, "$150-1,000": te.past_due.between(150, 1000, "right"),
                    "over $1,000": te.past_due > 1000}.items():
        x = te[k]
        size.append({"size": name, "from": a, "n": len(x), "unpaid": x.unpaid.mean(),
                     "model_auc": roc_auc_score(x.unpaid, p[k]), "amount_auc": roc_auc_score(x.unpaid, x.past_due),
                     "share_of_unpaid_dollars": (x.past_due * x.unpaid).sum() / (te.past_due * te.unpaid).sum()})
print(pd.DataFrame(drop).mean().sort_values(ascending=False).round(4).to_string())
print(pd.DataFrame(size).groupby("size").mean(numeric_only=True).round(3).to_string())
