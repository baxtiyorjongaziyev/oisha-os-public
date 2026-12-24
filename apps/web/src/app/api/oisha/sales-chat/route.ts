import { NextRequest, NextResponse } from "next/server";
import { proxyOishaBackend } from "@/lib/oishaProxy";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest): Promise<NextResponse> {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ detail: "Invalid JSON payload" }, { status: 400 });
  }

  return proxyOishaBackend(
    request,
    "/api/dashboard/sales-chat/ask",
    { real_data: false },
    { method: "POST", body, errorField: "answer" },
  );
}
