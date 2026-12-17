/**
 * Readable message from an axios error: prefers the API's `detail` (FastAPI
 * HTTPException / validation errors) over axios's generic
 * "Request failed with status code 400".
 */
export function apiErrorMessage(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })
    ?.response?.data?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((d) => (d && typeof d === "object" && "msg" in d ? String(d.msg) : String(d)))
      .join("; ");
  }
  return err instanceof Error ? err.message : fallback;
}
