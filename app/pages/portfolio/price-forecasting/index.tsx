import { useEffect } from "react";
import { useRouter } from "next/router";

export default function PriceForecastingIndex() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/portfolio/price-forecasting/dam");
  }, [router]);
  return null;
}
