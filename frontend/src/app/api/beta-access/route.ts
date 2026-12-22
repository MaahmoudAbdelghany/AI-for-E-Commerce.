import { NextRequest, NextResponse } from "next/server";

import {
  BETA_ACCESS_COOKIE_MAX_AGE_SECONDS,
  BETA_ACCESS_COOKIE_NAME,
  getConfiguredBetaInviteCodes,
  isBetaAccessEnabled,
  mintBetaAccessCookieValue,
  verifyBetaAccessCookieValue,
  verifyInviteCode,
} from "@/lib/beta-access";
import { readBoundedPostBody, shouldUseSecureCookie } from "@/lib/proxy";

export const dynamic = "force-dynamic";

function buildJsonResponse(
  status: number,
  body: Record<string, unknown>,
  requestId: string,
): NextResponse {
  return new NextResponse(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
      "X-Request-ID": requestId,
      "Cache-Control": "no-store",
    },
  });
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const requestId = crypto.randomUUID();
  if (!isBetaAccessEnabled()) {
    return buildJsonResponse(200, { enabled: false, authorized: true }, requestId);
  }
  const cookieVal = request.cookies.get(BETA_ACCESS_COOKIE_NAME)?.value;
  const verified = verifyBetaAccessCookieValue(cookieVal);
  return buildJsonResponse(200, { enabled: true, authorized: verified.valid }, requestId);
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  const requestId = crypto.randomUUID();
  const bounded = await readBoundedPostBody(request);
  if (!bounded.ok) {
    return buildJsonResponse(
      413,
      {
        code: "payload_too_large",
        error_code: "payload_too_large",
        message: "Request body exceeds the maximum allowed size of 64 KiB.",
        retriable: false,
        request_id: requestId,
        details: null,
      },
      requestId,
    );
  }

  if (!isBetaAccessEnabled()) {
    return buildJsonResponse(200, { enabled: false, authorized: true }, requestId);
  }

  let parsedBody: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(bounded.body);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      throw new Error("Expected JSON object");
    }
    parsedBody = parsed as Record<string, unknown>;
  } catch {
    return buildJsonResponse(
      422,
      {
        code: "validation_error",
        error_code: "validation_error",
        message: "Malformed JSON body.",
        retriable: false,
        request_id: requestId,
        details: null,
      },
      requestId,
    );
  }

  if (parsedBody.beta_acknowledged !== true) {
    return buildJsonResponse(
      422,
      {
        code: "beta_acknowledgement_required",
        error_code: "beta_acknowledgement_required",
        message: "You must acknowledge the closed-beta terms before continuing.",
        retriable: false,
        request_id: requestId,
        details: null,
      },
      requestId,
    );
  }

  if (getConfiguredBetaInviteCodes().length === 0) {
    return buildJsonResponse(
      503,
      {
        code: "beta_access_misconfigured",
        error_code: "beta_access_misconfigured",
        message: "Closed-beta access is not configured on this server.",
        retriable: false,
        request_id: requestId,
        details: null,
      },
      requestId,
    );
  }

  const rawInviteCode = typeof parsedBody.invite_code === "string" ? parsedBody.invite_code : "";
  const matchedCode = verifyInviteCode(rawInviteCode);
  if (!matchedCode) {
    return buildJsonResponse(
      403,
      {
        code: "beta_invite_invalid",
        error_code: "beta_invite_invalid",
        message: "Invalid closed-beta invite code.",
        retriable: false,
        request_id: requestId,
        details: null,
      },
      requestId,
    );
  }

  const cookieValue = mintBetaAccessCookieValue(matchedCode);
  if (!cookieValue) {
    return buildJsonResponse(
      503,
      {
        code: "beta_access_misconfigured",
        error_code: "beta_access_misconfigured",
        message: "Closed-beta access signing secret is not configured.",
        retriable: false,
        request_id: requestId,
        details: null,
      },
      requestId,
    );
  }

  const response = buildJsonResponse(200, { enabled: true, authorized: true }, requestId);
  response.cookies.set(BETA_ACCESS_COOKIE_NAME, cookieValue, {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    secure: shouldUseSecureCookie(request),
    maxAge: BETA_ACCESS_COOKIE_MAX_AGE_SECONDS,
  });
  return response;
}
