"""
Shadow settlement: the supplier's resettlement invoice, in the layout of the monthly workbook.

It does no pricing of its own. Every figure is a formula (Formulas page) or a deal (Hedging, DAM);
a figure that cannot be worked out stays empty and says why.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import settlement
from controllers.settlement_supply import ZONES

OPTIONAL = ("Sleeve fees", "Previous payments", "LZ/HUB differential")

TERMS = ("Fixed AS adder", "Credit fee rate")


def _add(*values: float | None) -> float | None:
    """A total with a missing part is missing too, never a smaller number."""
    return None if any(v is None for v in values) else sum(values)


def _line(name: str, mwh: float | None, amount: float | None) -> dict:
    return {"name": name, "mwh": mwh, "amount": amount, "price": amount / mwh if amount is not None and mwh else None}


def build_invoice(charges: dict, supply: dict) -> dict:
    found = {c["name"]: c for c in charges["charges"]}
    problems: list[str] = []

    def value(name: str) -> float | None:
        c = found.get(name)
        if c is None:
            if name not in OPTIONAL:
                problems.append(f"{name}: there is no formula with this name.")
            return None
        if c["problem"]:
            if trades or "no deals" not in c["problem"]:  # that reason is already given once
                problems.append(f"{name}: {c['problem']}")
            return None  # some days only: not a month figure
        return c["value"]

    trades = supply["trades"]
    if not trades:
        problems.append("There are no deals for this month in Hedging or DAM.")
    problems += [f"{t}: this supplier term is not on the Formulas page for this month." for t in TERMS if t not in found]

    def traded(**where) -> dict:
        rows = [t for t in trades if all(t[k] == v for k, v in where.items())]
        return {"mwh": sum(t["mwh"] for t in rows), "amount": sum(t["amount"] for t in rows)}

    def total(rows: list[dict]) -> dict:
        return _line("Total", _add(*(r["mwh"] for r in rows)), _add(*(r["amount"] for r in rows)))

    excess = [_line(z, value(f"Excess volume {z}"), value(f"Excess amount {z}")) for z in ZONES]
    deficiency = [_line(z, value(f"Deficiency volume {z}"), value(f"Deficiency amount {z}")) for z in ZONES]
    ancillary = [_line(z, traded(zone=z)["mwh"] if trades else None, value(f"Ancillary amount {z}")) for z in ZONES]
    more, less, services = total(excess), total(deficiency), total(ancillary)

    credit = value("Credit fee")
    paid, differential, sleeve = (value(n) for n in ("Previous payments", "LZ/HUB differential", "Sleeve fees"))
    fees = [t["fee"] for t in trades if t["fee"] is not None]
    if fees:  # the deals' own fees; a month figure typed on the Formulas page is only for a month without them
        if sleeve is not None:
            problems.append("Sleeve fees: the deals have their own fees, so the month figure on the Formulas page is not used.")
        sleeve = sum(fees)
        without = sorted({t["deal"] for t in trades if t["no_fee_mwh"]})
        if without:
            problems.append(f"Sleeve fees: no fee is entered on all or part of {len(without)} deals: {', '.join(without[:10])}"
                            f"{' and more' if len(without) > 10 else ''}. Enter 0 where there is none.")
    due = _add(credit, paid or 0, differential or 0)

    load, before = value("Load total"), value("Load before losses")
    # The resettlement is the energy only; the shared charges and fees have their own lines.
    resettled = _line("Resettlement", _add(more["mwh"], less["mwh"]), _add(more["amount"], less["amount"]))
    charged = _line("Resettlement with charges", resettled["mwh"], _add(resettled["amount"], services["amount"], due))
    dam, block = traded(kind="dam"), traded(kind="block")
    losses = None if load is None or before is None else before - load
    # The day-ahead line carries the sleeve fees, as in the workbook.
    lines = [charged,
             _line("Day-ahead trades with sleeve fees", *((dam["mwh"], dam["amount"] + (sleeve or 0)) if trades else (None, None))),
             _line("Blocks", *(block.values() if trades else (None, None)))]
    whole = _line("Total with losses", _add(*(x["mwh"] for x in lines), losses), _add(*(x["amount"] for x in lines)))
    lines = [resettled, _line("Shared charges on our deals", None, services["amount"]), _line("Credit fee", None, credit),
             *(_line(n, None, v) for n, v in (("Previous payments", paid), ("LZ/HUB differential", differential)) if v),
             *lines, _line("Losses", losses, None)]
    return {
        "month": charges["month"], "run": charges["run"], "days": charges["days"], "days_loaded": charges["days_loaded"],
        "excess": [*excess, more], "deficiency": [*deficiency, less], "ancillary": [*ancillary, services],
        "fees": {"credit": credit, "previous": paid, "differential": differential, "due": due, "sleeve": sleeve},
        "breakup": [*lines, whole],
        # Always all-in: deals, sleeve fees, resettlement, shared charges, fees and losses, per MWh of load before losses.
        "average_buying_rate": whole["price"],
        "trades": [{**t, "price": t["amount"] / t["mwh"] if t["mwh"] else None} for t in trades],
        "problems": list(dict.fromkeys(problems)), "left_out": supply["left_out"],
    }


async def get_invoice(db: AsyncSession, month: str, run: str) -> dict:
    charges, supply = await settlement.work_out(db, month, run)
    return build_invoice(charges, supply)
