import "../styles/globals.css";
import type { AppProps } from "next/app";
import { useEffect, useState } from "react";
import { useRouter } from "next/router";
import CommissionLayout from "../components/CommissionLayout";
import ChatWidget from "../components/ChatWidget";
import VoiceWidget from "../components/VoiceWidget";
import PastDueTour from "../components/PastDueTour";
import { isLoggedIn, isTester } from "../utils/auth";

export default function App({ Component, pageProps }: AppProps) {
  const router = useRouter();

  // Testers only have the Past Due pages: send them there from anywhere else.
  const [tester, setTester] = useState(false);
  useEffect(() => {
    const t = isLoggedIn() && isTester();
    setTester(t);
    const open = router.pathname === "/login" || router.pathname.startsWith("/past-due");
    if (t && (!open || router.pathname === "/past-due/upload")) router.replace("/past-due/today");
  }, [router, router.pathname]);

  const showWidget =
    !tester &&
    router.pathname !== "/agent" && router.pathname !== "/document-parser";

  if (
    router.pathname.startsWith("/commission") &&
    router.pathname !== "/commission"
  ) {
    return (
      <>
        <CommissionLayout>
          <Component {...pageProps} />
        </CommissionLayout>
        {showWidget && <ChatWidget />}
        {showWidget && <VoiceWidget />}
      </>
    );
  }

  return (
    <>
      <Component {...pageProps} />
      <PastDueTour />
      {showWidget && <ChatWidget />}
      {showWidget && <VoiceWidget />}
    </>
  );
}
