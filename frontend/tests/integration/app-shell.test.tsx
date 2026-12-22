import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "@/components/shell/AppShell";
import { ShopSessionProvider, useShopSession } from "@/context/ShopSessionContext";
import type { HealthResponse, MarketsResponse } from "@/lib/contracts";
import { getDictionary } from "@/lib/i18n";
import { MARKET_SESSIONS_STORAGE_KEY, PREFS_STORAGE_KEY } from "@/lib/storage";

const MOCK_MARKETS: MarketsResponse = {
  markets: [
    {
      country: "EG",
      currency: "EGP",
      name_en: "Egypt",
      name_ar: "مصر",
      currency_label_en: "EGP",
      currency_label_ar: "جنيه مصري",
      serper_gl: "eg",
      stores: [
        { store_id: "noon", label_en: "Noon", label_ar: "نون", primary_domain: "noon.com" },
        { store_id: "amazon", label_en: "Amazon", label_ar: "أمازون", primary_domain: "amazon.eg" },
      ],
    },
    {
      country: "SA",
      currency: "SAR",
      name_en: "Saudi Arabia",
      name_ar: "السعودية",
      currency_label_en: "SAR",
      currency_label_ar: "ريال سعودي",
      serper_gl: "sa",
      stores: [
        { store_id: "noon", label_en: "Noon", label_ar: "نون", primary_domain: "noon.com" },
        { store_id: "amazon", label_en: "Amazon", label_ar: "أمازون", primary_domain: "amazon.sa" },
      ],
    },
    {
      country: "AE",
      currency: "AED",
      name_en: "United Arab Emirates",
      name_ar: "الإمارات",
      currency_label_en: "AED",
      currency_label_ar: "درهم إماراتي",
      serper_gl: "ae",
      stores: [
        { store_id: "noon", label_en: "Noon", label_ar: "نون", primary_domain: "noon.com" },
        { store_id: "amazon", label_en: "Amazon", label_ar: "أمازون", primary_domain: "amazon.ae" },
      ],
    },
  ],
  default_country: "EG",
  default_store: "both",
  request_id: "req-markets-1",
};

const MOCK_HEALTH: HealthResponse = {
  status: "ok",
  app_env: "local",
  catalog_mode: "seed",
  llm_mode: "fake",
  cache_backend: "memory",
  session_backend: "sqlite",
  version: "0.1.0",
};

function SessionProbe() {
  const { country, store, parsedMaxBudget, activeMarketSession, appendMarketTurn } = useShopSession();

  return (
    <div>
      <div data-testid="probe-country">{country}</div>
      <div data-testid="probe-store">{store}</div>
      <div data-testid="probe-budget">{parsedMaxBudget ?? "none"}</div>
      <div data-testid="probe-session-active">{String(activeMarketSession.hasActiveSession)}</div>
      <div data-testid="probe-messages-count">{activeMarketSession.messages.length}</div>
      <button
        type="button"
        onClick={() =>
          appendMarketTurn({
            hasActiveSession: true,
            userMessage: {
              id: `u-${country}`,
              role: "user",
              content: `query-${country}`,
              createdAtIso: "2026-11-16T20:00:00Z",
            },
          })
        }
      >
        Seed Active Turn
      </button>
    </div>
  );
}

function mockHealthyEndpoints(
  options: { betaEnabled?: boolean; betaAuthorized?: boolean } = {},
) {
  let authorized = options.betaAuthorized ?? true;
  const enabled = options.betaEnabled ?? false;

  return vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.endsWith("/api/beta-access")) {
      if ((init?.method ?? "GET").toUpperCase() === "POST") {
        const parsed = JSON.parse(String(init?.body ?? "{}")) as {
          invite_code?: string;
          beta_acknowledged?: boolean;
        };
        if (!parsed.beta_acknowledged) {
          return new Response(
            JSON.stringify({
              code: "beta_acknowledgement_required",
              error_code: "beta_acknowledgement_required",
              message: "Ack required",
              retriable: false,
              request_id: "req-beta-ack",
              details: null,
            }),
            { status: 422, headers: { "Content-Type": "application/json" } },
          );
        }
        if (parsed.invite_code !== "BETA-OK-2026") {
          return new Response(
            JSON.stringify({
              code: "beta_invite_invalid",
              error_code: "beta_invite_invalid",
              message: "Invalid invite code",
              retriable: false,
              request_id: "req-beta-403",
              details: null,
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }
        authorized = true;
        return new Response(JSON.stringify({ enabled: true, authorized: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ enabled, authorized }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.endsWith("/api/v1/markets")) {
      return new Response(JSON.stringify(MOCK_MARKETS), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.endsWith("/api/health") || url.endsWith("/health")) {
      return new Response(JSON.stringify(MOCK_HEALTH), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.endsWith("/api/v1/session-reset")) {
      return new Response(JSON.stringify({ ok: true, country: "EG" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response("Not Found", { status: 404 });
  });
}

describe("AppShell & ShopSessionContext (integration)", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("ShopSessionProvider hydrates markets/health, isolates EG/SA/AE sessions, and preserves active session state on store/budget change", async () => {
    const user = userEvent.setup();
    const fetchMock = mockHealthyEndpoints();
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ShopSessionProvider>
        <AppShell>
          <SessionProbe />
        </AppShell>
      </ShopSessionProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("متصل");
    });

    expect(screen.getByTestId("probe-country")).toHaveTextContent("EG");
    expect(screen.getByTestId("probe-store")).toHaveTextContent("both");
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("false");

    // Seed EG session
    await user.click(screen.getByRole("button", { name: "Seed Active Turn" }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("true");
    expect(screen.getByTestId("probe-messages-count")).toHaveTextContent("1");

    // Changing store and budget preserves EG active session
    await user.click(screen.getByRole("radio", { name: "نون" }));
    const budgetInput = screen.getByLabelText(/أقصى ميزانية/);
    await user.type(budgetInput, "2500");

    expect(screen.getByTestId("probe-store")).toHaveTextContent("noon");
    expect(screen.getByTestId("probe-budget")).toHaveTextContent("2500.00");
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("true");

    // Switch to Saudi Arabia -> isolated empty session
    await user.click(screen.getByRole("radio", { name: /السعودية/ }));
    expect(screen.getByTestId("probe-country")).toHaveTextContent("SA");
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("false");
    expect(screen.getByTestId("probe-messages-count")).toHaveTextContent("0");

    // Seed SA session, switch back to EG, then click New Chat (clears EG only + calls session-reset)
    await user.click(screen.getByRole("button", { name: "Seed Active Turn" }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("true");

    await user.click(screen.getByRole("radio", { name: /مصر/ }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("true");

    await user.click(screen.getByRole("button", { name: /محادثة جديدة/ }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("false");
    expect(screen.getByTestId("probe-messages-count")).toHaveTextContent("0");
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/v1/session-reset")),
      ).toBe(true);
    });

    // Verify SA session survived EG New Chat reset
    await user.click(screen.getByRole("radio", { name: /السعودية/ }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("true");
    expect(screen.getByTestId("probe-messages-count")).toHaveTextContent("1");
  });

  it("LanguageToggle switches dir=rtl/ltr and document lang without reload and renders RTL layout", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("fetch", mockHealthyEndpoints());

    render(
      <ShopSessionProvider>
        <AppShell>
          <SessionProbe />
        </AppShell>
      </ShopSessionProvider>,
    );

    expect(document.documentElement.lang).toBe("ar");
    expect(document.documentElement.dir).toBe("rtl");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("مساعد التسوق الذكي");

    await user.click(screen.getByRole("button", { name: "تبديل اللغة" }));

    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Smart Shopping Advisor");
    expect(screen.getByRole("button", { name: /Start a new chat/i })).toHaveTextContent("New Chat");
    expect(JSON.parse(window.localStorage.getItem(PREFS_STORAGE_KEY) ?? "{}")).toMatchObject({
      language: "en",
    });

    await user.click(screen.getByRole("button", { name: "Switch language" }));
    expect(document.documentElement.lang).toBe("ar");
    expect(document.documentElement.dir).toBe("rtl");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("مساعد التسوق الذكي");
  });

  it("recovers from corrupted localStorage, renders MARKET_REGISTRY_FALLBACK on 503, and flags invalid budget", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem(PREFS_STORAGE_KEY, "{corrupt");
    window.localStorage.setItem(MARKET_SESSIONS_STORAGE_KEY, "{corrupt");

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValue(
        new Response(
          JSON.stringify({
            error_code: "backend_unreachable",
            message: "Backend service is temporarily unavailable.",
            retriable: true,
            request_id: "req-down",
            details: null,
          }),
          { status: 503, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    render(
      <ShopSessionProvider>
        <AppShell>
          <SessionProbe />
        </AppShell>
      </ShopSessionProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/غير متصل/)).toBeInTheDocument();
      expect(screen.getByText(/عرض الأسواق الافتراضية/)).toBeInTheDocument();
    });

    // All 3 fallback markets remain interactive
    expect(screen.getByRole("radio", { name: /مصر/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /السعودية/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /الإمارات/ })).toBeInTheDocument();

    const budgetInput = screen.getByLabelText(/أقصى ميزانية/);
    await user.type(budgetInput, "-50");

    expect(budgetInput).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("أكبر من صفر");

    await user.click(screen.getByRole("button", { name: "مسح" }));
    expect(budgetInput).toHaveAttribute("aria-invalid", "false");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("HealthBadge displays degraded status and guards overlapping refreshHealth responses out of order", async () => {
    const user = userEvent.setup();
    let healthCall = 0;
    let resolveSlowRefresh!: (res: Response) => void;
    let slowSignal: AbortSignal | undefined;

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.endsWith("/api/v1/markets")) {
          return new Response(JSON.stringify(MOCK_MARKETS), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/health") || url.endsWith("/health")) {
          healthCall += 1;
          if (healthCall === 1) {
            return new Response(JSON.stringify({ ...MOCK_HEALTH, status: "degraded" }), {
              status: 200,
              headers: { "Content-Type": "application/json" },
            });
          }
          if (healthCall === 2) {
            slowSignal = init?.signal ?? undefined;
            return new Promise<Response>((resolve) => {
              resolveSlowRefresh = resolve;
            });
          }
          return new Response(JSON.stringify({ ...MOCK_HEALTH, status: "ok" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response("Not Found", { status: 404 });
      }),
    );

    render(
      <ShopSessionProvider>
        <AppShell>
          <SessionProbe />
        </AppShell>
      </ShopSessionProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("تشغيل مقلّص");
    });

    const refreshBtn = screen.getByRole("button", { name: "تحديث حالة الخدمة" });
    await user.click(refreshBtn);
    await user.click(refreshBtn);

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("متصل");
    });
    expect(slowSignal?.aborted).toBe(true);

    // Even if the superseded request settled with degraded, latest "ok" must hold.
    resolveSlowRefresh(
      new Response(JSON.stringify({ ...MOCK_HEALTH, status: "degraded" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("متصل");
    });
  });

  it("renders bilingual §5A legal footer & modal (Privacy, Terms, Cookies, Non-Affiliation, Support) and clears all markets data (F-85..F-89)", async () => {
    vi.stubEnv("NEXT_PUBLIC_SUPPORT_EMAIL", "privacy@shop-beta.test");
    const user = userEvent.setup();
    const arDict = getDictionary("ar");
    const enDict = getDictionary("en");
    const fetchMock = mockHealthyEndpoints();
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ShopSessionProvider>
        <AppShell>
          <SessionProbe />
        </AppShell>
      </ShopSessionProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("status", { name: /حالة الخدمة/ })).toHaveTextContent("متصل");
    });

    // Footer non-affiliation notice & configured support email visible in Arabic RTL
    const footer = screen.getByRole("contentinfo", { name: arDict.legal.footerRegionLabel });
    expect(footer).toHaveTextContent(arDict.legal.nonAffiliationBanner);
    expect(footer).toHaveTextContent("privacy@shop-beta.test");

    // Seed both EG and SA sessions
    await user.click(screen.getByRole("button", { name: "Seed Active Turn" }));
    await user.click(screen.getByRole("radio", { name: /السعودية/ }));
    await user.click(screen.getByRole("button", { name: "Seed Active Turn" }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("true");

    // Open LegalModal in Arabic RTL and inspect Privacy, Terms, Cookies, and Contact tabs
    await user.click(screen.getByRole("button", { name: arDict.legal.privacyButton }));
    const dialog = screen.getByRole("dialog", { name: arDict.legal.modalTitle });
    expect(dialog).toHaveTextContent(arDict.legal.privacy.crossBorder);

    await user.click(screen.getByRole("tab", { name: arDict.legal.termsButton }));
    expect(dialog).toHaveTextContent(arDict.legal.terms.dynamicPrices);
    expect(dialog).toHaveTextContent(arDict.legal.terms.readOnlyAdvisor);
    expect(dialog).toHaveTextContent(arDict.legal.terms.nonAffiliation);

    await user.click(screen.getByRole("tab", { name: arDict.legal.cookiesButton }));
    expect(dialog).toHaveTextContent("commerce_ai_sessions");
    expect(dialog).toHaveTextContent("commerce_ai_beta_access");
    expect(dialog).toHaveTextContent("localStorage");

    await user.click(screen.getByRole("tab", { name: arDict.legal.contactButton }));
    expect(dialog).toHaveTextContent("privacy@shop-beta.test");

    // Close modal with Escape key
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    // Switch to English LTR and verify disclosures switch cleanly
    await user.click(screen.getByRole("button", { name: arDict.shell.languageToggleLabel }));
    expect(screen.getByRole("contentinfo")).toHaveTextContent(enDict.legal.nonAffiliationBanner);

    // Click "Clear All Markets Data" -> clears EG & SA locally AND posts { all_markets: true }
    await user.click(screen.getByRole("button", { name: enDict.legal.clearAllDataAria }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("false");
    expect(screen.getByTestId("probe-messages-count")).toHaveTextContent("0");
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(
          ([url, init]) =>
            String(url).endsWith("/api/v1/session-reset") &&
            String(init?.body ?? "").includes('"all_markets":true'),
        ),
      ).toBe(true);
    });

    await user.click(screen.getByRole("radio", { name: /Egypt/ }));
    expect(screen.getByTestId("probe-session-active")).toHaveTextContent("false");
    expect(screen.getByTestId("probe-messages-count")).toHaveTextContent("0");
  });

  it("renders BetaAccessGate ONLY when enabled & unauthorized and unlocks via invite code + acknowledgement (F-98)", async () => {
    const user = userEvent.setup();
    const arDict = getDictionary("ar");
    const enDict = getDictionary("en");
    const fetchMock = mockHealthyEndpoints({ betaEnabled: true, betaAuthorized: false });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ShopSessionProvider>
        <AppShell>
          <SessionProbe />
        </AppShell>
      </ShopSessionProvider>,
    );

    const dialog = await screen.findByRole("dialog", { name: arDict.betaGate.title });
    expect(dialog).toBeInTheDocument();

    // Submitting empty form shows invite code required error
    await user.click(screen.getByRole("button", { name: arDict.betaGate.submitButton }));
    expect(screen.getByRole("alert")).toHaveTextContent(arDict.betaGate.errorCodeRequired);

    // Typing code without acknowledgement shows acknowledgement required error
    const codeInput = screen.getByLabelText(arDict.betaGate.inviteCodeLabel);
    await user.type(codeInput, "WRONG-CODE");
    await user.click(screen.getByRole("button", { name: arDict.betaGate.submitButton }));
    expect(screen.getByRole("alert")).toHaveTextContent(arDict.betaGate.errorAckRequired);

    // Checking acknowledgement with wrong code returns 403 invalid code error
    const ackCheckbox = screen.getByRole("checkbox");
    await user.click(ackCheckbox);
    await user.click(screen.getByRole("button", { name: arDict.betaGate.submitButton }));
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(arDict.betaGate.errorInvalidCode);
    });

    // Language toggle inside modal works cleanly before unlock
    const langButtons = screen.getAllByRole("button", { name: arDict.shell.languageToggleLabel });
    await user.click(langButtons[langButtons.length - 1]!);
    expect(screen.getByRole("dialog", { name: enDict.betaGate.title })).toBeInTheDocument();

    // Valid invite code + acknowledgement unlocks workspace cleanly
    await user.clear(screen.getByLabelText(enDict.betaGate.inviteCodeLabel));
    await user.type(screen.getByLabelText(enDict.betaGate.inviteCodeLabel), "BETA-OK-2026");
    await user.click(screen.getByRole("button", { name: enDict.betaGate.submitButton }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
  });

  it("HealthBadge never leaks internal dev modes in production tooltip (F-82)", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubGlobal("fetch", mockHealthyEndpoints());

    render(
      <ShopSessionProvider>
        <AppShell>
          <SessionProbe />
        </AppShell>
      </ShopSessionProvider>,
    );

    const statusBadge = await screen.findByRole("status", { name: /حالة الخدمة/ });
    await waitFor(() => {
      expect(statusBadge).toHaveTextContent("متصل");
    });
    const title = statusBadge.getAttribute("title") ?? "";
    expect(title).not.toContain("seed");
    expect(title).not.toContain("fake");
    expect(title).toContain("0.1.0");
  });
});
