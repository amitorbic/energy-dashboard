import React from "react";
import SettlementMonth, { Section, show } from "../../../components/SettlementMonth";

export default function DealsUsedPage() {
  return (
    <SettlementMonth title="Deals Used" subtitle="The Hedging and DAM deals behind the month's resettlement.">
      {(data) => data.trades.length > 0 && (
        <Section title="Deals used" heads={["Deal", "Type", "Location", "MWh", "Price", "Amount $", "Sleeve fee $"]}
          rows={data.trades.map((t) => [t.deal, t.kind === "dam" ? "Day-ahead" : "Block", t.location, show(t.mwh, 4), show(t.price, 4), show(t.amount), show(t.fee)])} />
      )}
    </SettlementMonth>
  );
}
