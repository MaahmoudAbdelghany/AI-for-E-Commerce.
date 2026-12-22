"use client";

import { useCallback, useState } from "react";

import { useShopSession } from "@/context/ShopSessionContext";

import { LegalModal, type LegalTabId } from "./LegalModal";

function resolveSupportEmail(): string | null {
  const raw = process.env.NEXT_PUBLIC_SUPPORT_EMAIL?.trim();
  if (!raw || !raw.includes("@")) {
    return null;
  }
  return raw;
}

/**
 * Persistent bilingual (Arabic RTL / English LTR) legal footer exposing §5A disclosures:
 * Non-affiliation (`F-88`), Privacy & Cross-Border Notice (`F-85`), Terms & Dynamic Prices (`F-86`),
 * Cookies/localStorage + Clear All Markets Data (`F-87`), and Support/Data-Rights Contact (`F-89`).
 */
export function LegalFooter() {
  const { t, clearAllMarketsData } = useShopSession();
  const [modalOpen, setModalOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<LegalTabId>("privacy");
  const [clearDone, setClearDone] = useState(false);
  const supportEmail = resolveSupportEmail();

  const openTab = useCallback((tab: LegalTabId) => {
    setActiveTab(tab);
    setModalOpen(true);
  }, []);

  const handleClearAll = useCallback(() => {
    clearAllMarketsData();
    setClearDone(true);
  }, [clearAllMarketsData]);

  return (
    <>
      <footer
        aria-label={t.legal.footerRegionLabel}
        className="mt-8 border-t border-slate-200 bg-white"
      >
        <div className="mx-auto flex w-full max-w-7xl flex-col gap-3 px-3 py-4 text-xs text-slate-600 sm:px-6 lg:px-8">
          <p className="leading-relaxed text-slate-700">{t.legal.nonAffiliationBanner}</p>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <nav aria-label={t.legal.modalTitle} className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => openTab("privacy")}
                className="font-semibold text-teal-800 underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
              >
                {t.legal.privacyButton}
              </button>
              <span aria-hidden="true" className="text-slate-300">
                ·
              </span>
              <button
                type="button"
                onClick={() => openTab("terms")}
                className="font-semibold text-teal-800 underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
              >
                {t.legal.termsButton}
              </button>
              <span aria-hidden="true" className="text-slate-300">
                ·
              </span>
              <button
                type="button"
                onClick={() => openTab("cookies")}
                className="font-semibold text-teal-800 underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
              >
                {t.legal.cookiesButton}
              </button>
              <span aria-hidden="true" className="text-slate-300">
                ·
              </span>
              <button
                type="button"
                onClick={() => openTab("contact")}
                className="font-semibold text-teal-800 underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
              >
                {t.legal.contactButton}
              </button>
              {supportEmail && (
                <>
                  <span aria-hidden="true" className="text-slate-300">
                    ·
                  </span>
                  <a
                    href={`mailto:${supportEmail}`}
                    dir="ltr"
                    className="font-medium text-slate-700 underline hover:text-teal-800"
                  >
                    {supportEmail}
                  </a>
                </>
              )}
            </nav>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={handleClearAll}
                aria-label={t.legal.clearAllDataAria}
                className="rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-800 transition-colors hover:bg-rose-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-700"
              >
                {t.legal.clearAllDataButton}
              </button>
              {clearDone && (
                <span role="status" className="text-[11px] font-medium text-emerald-800">
                  {t.legal.clearAllDataDone}
                </span>
              )}
            </div>
          </div>
        </div>
      </footer>

      <LegalModal
        open={modalOpen}
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        onClose={() => setModalOpen(false)}
        onClearAllData={handleClearAll}
        clearDone={clearDone}
        supportEmail={supportEmail}
        t={t}
      />
    </>
  );
}
