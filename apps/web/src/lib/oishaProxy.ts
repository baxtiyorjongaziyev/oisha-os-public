import { NextRequest, NextResponse } from "next/server";

type ErrorField = "message" | "answer" | "detail";

export async function proxyOishaBackend(
  request: NextRequest,
  backendPath: string,
  fallbackBody: Record<string, unknown>,
  options: { method?: "GET" | "POST"; body?: unknown; errorField?: ErrorField } = {},
): Promise<NextResponse> {
  const baseUrl =
    process.env.INTERNAL_API_URL ??
    process.env.OISHA_API_URL ??
    process.env.NEXT_PUBLIC_OISHA_API_URL ??
    "http://127.0.0.1:8080";

  const headers: HeadersInit = {};
  const cookie = request.headers.get("cookie");
  if (cookie) headers["cookie"] = cookie;
  const authHeader = request.headers.get("authorization");
  if (authHeader) headers["authorization"] = authHeader;

  const init: RequestInit = { method: options.method ?? "GET", cache: "no-store", headers };
  if (options.body !== undefined) {
    headers["content-type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }

  try {
    const response = await fetch(`${baseUrl.replace(/\/$/, "")}${backendPath}`, init);
    const payload = await response.json();
    return NextResponse.json(payload, { status: response.status });
  } catch (error) {
    const errText = `Oisha API unavailable: ${error instanceof Error ? error.message : "unknown error"}`;
    const errField = options.errorField ?? "message";
    return NextResponse.json({ ...fallbackBody, [errField]: errText }, { status: 503 });
  }
}
