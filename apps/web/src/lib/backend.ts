/** Address of the FastAPI backend. It decides who may see what, from the visitor's own session. */
export function backendUrl(path: string): string {
  const base = (
    process.env.INTERNAL_API_URL ||
    process.env.OISHA_API_URL ||
    process.env.NEXT_PUBLIC_API_URL ||
    "http://127.0.0.1:8080"
  ).trim();
  const origin = base.replace(/\/+$/, "").replace(/\/api\/v1$/, "").replace(/\/api$/, "");
  return `${origin}${path.startsWith("/") ? path : `/${path}`}`;
}
