import React from "react";
import SettlementMonth, { Invoice, Line, Section, show } from "../../../components/SettlementMonth";
import { monthName } from "../../../components/SettlementLayout";

const heads = ["Zone", "MWh", "Average price", "Amount $"];
const priced = (lines: Line[]) => lines.map((l) => [l.name, show(l.mwh), show(l.price), show(l.amount)]);

/** Excess and deficiency together, zone by zone. */
const net = (data: Invoice): Line[] => data.excess.map((more, i) => {
  const less = data.deficiency[i];
  const mwh = more.mwh == null || less.mwh == null ? null : more.mwh + less.mwh;
  const amount = more.amount == null || less.amount == null ? null : more.amount + less.amount;
  return { name: more.name, mwh, amount, price: amount != null && mwh ? amount / mwh : null };
});

export default function ResettlementPage() {
  return (
    <SettlementMonth title="Resettlement Summary" subtitle="Our ERCOT load against our deals in Hedging and DAM. A minus amount is owed to us.">
      {(data) => (
        <>
          <Section title="Average buying rate"
            note="All-in: deals, sleeve fees, resettlement, shared charges, fees and losses, per MWh of load before losses."
            heads={["Month", "MWh", "Total cost $", "Average buying rate $/MWh"]}
            rows={data.breakup.slice(-1).map((l) => [monthName(data.month), show(l.mwh), show(l.amount), show(data.average_buying_rate)])} />
          <Section title="Excess" note="Load above our deals, at the real-time price, shared charges and the Fixed AS adder."
            heads={heads} rows={priced(data.excess)} />
          <Section title="Deficiency" note="Load below our deals, at the real-time price, shared charges and the Fixed AS adder."
            heads={heads} rows={priced(data.deficiency)} />
          <Section title="Net resettlement" note="Excess and deficiency together." heads={heads} rows={priced(net(data))} />
          <Section title="Month summary" heads={["Item", ...heads.slice(1)]} rows={priced(data.breakup)} />
        </>
      )}
    </SettlementMonth>
  );
}
