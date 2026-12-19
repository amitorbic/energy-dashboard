// Server side only (pages/api). These routes spend OpenAI credits, so the login is
// checked with the backend first: a token is not trusted just because it is there.
const FASTAPI = process.env.INTERNAL_API_URL ?? "http://127.0.0.1:8001";

/** Null when this login may use the AI tools; otherwise the status and message to answer with. */
export async function refuseAiUse(token: unknown): Promise<{ status: number; error: string } | null> {
  if (typeof token !== "string" || !token.trim()) return { status: 401, error: "Unauthorized" };
  let me: { role?: string | number };
  try {
    const r = await fetch(`${FASTAPI}/api/auth/me`, {
      headers: { Authorization: `Bearer ${token.trim()}` },
      signal: AbortSignal.timeout(10_000),
    });
    if (!r.ok) return { status: r.status === 401 || r.status === 403 ? 401 : 503, error: "Unauthorized" };
    me = await r.json();
  } catch {
    return { status: 503, error: "The login could not be checked. Try again." };
  }
  // The backend has just checked the signature, so the claims can be read here.
  // /auth/me also answers while a first-login password change is still due.
  try {
    const claims = JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString());
    if (claims.must_change_password) return { status: 403, error: "Change your password first." };
  } catch {
    return { status: 401, error: "Unauthorized" };
  }
  if (String(me.role) === "9") return { status: 403, error: "This is not part of the test." };
  return null;
}
