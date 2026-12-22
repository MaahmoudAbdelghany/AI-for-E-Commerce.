import type { NextRequest } from "next/server";

import { proxyHealthRequest } from "@/lib/proxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  return proxyHealthRequest(request);
}

export async function HEAD(request: NextRequest) {
  return proxyHealthRequest(request);
}
