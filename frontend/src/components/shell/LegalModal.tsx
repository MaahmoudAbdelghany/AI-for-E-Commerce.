"use client";

import { useEffect } from "react";

import type { TranslationDictionary } from "@/lib/i18n";

export type LegalTabId = "privacy" | "terms" | "cookies" | "contact";

export interface LegalModalProps {
  open: boolean;
  activeTab: LegalTabId;
  onSelectTab: (tab: LegalTabId) => void;
  onClose: () => void;
  onClearAllData: () => void;
  clearDone: boolean;
  supportEmail: string | null;
  t: TranslationDictionary;
}

/**
 * Accessible bilingual (Arabic RTL / English LTR) legal & privacy disclosure dialog
 * covering Privacy/Cross-Border (`F-85`), Terms/Prices/Read-Only AI (`F-86`),
 * Cookies/localStorage (`F-87`), Non-Affiliation (`F-88`), and Support/Data-Rights (`F-89`).
 */
export function LegalModal({
  open,
  activeTab,
  onSelectTab,
  onClose,
  onClearAllData,
  clearDone,
  supportEmail,
  t,
}: LegalModalProps) {
  useEffect(() => {
    if (!open) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [onClose, open]);

  if (!open) {
    return null;
  }

  const tabs: Array<{ id: LegalTabId; label: string }> = [
    { id: "privacy", label: t.legal.privacyButton },
    { id: "terms", label: t.legal.termsButton },
    { id: "cookies", label: t.legal.cookiesButton },
    { id: "contact", label: t.legal.contactButton },
  ];

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        type="button"
        tabIndex={-1}
        aria-label={t.legal.modalCloseLabel}
        onClick={onClose}
        className="fixed inset-0 bg-slate-900/50 backdrop-blur-xs"
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="legal-modal-title"
        className="relative z-10 flex max-h-[85vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl"
      >
        <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-4 py-3 sm:px-5">
          <h2 id="legal-modal-title" className="text-base font-bold text-slate-900">
            {t.legal.modalTitle}
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label={t.legal.modalCloseLabel}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
          >
            ✕
          </button>
        </div>

        <div
          role="tablist"
          aria-label={t.legal.modalTitle}
          className="flex flex-wrap gap-1.5 border-b border-slate-100 bg-slate-50 px-4 py-2.5 sm:px-5"
        >
          {tabs.map((tab) => {
            const selected = tab.id === activeTab;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => onSelectTab(tab.id)}
                className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700 ${
                  selected
                    ? "bg-teal-700 text-white"
                    : "border border-slate-200 bg-white text-slate-700 hover:bg-slate-100"
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        <div className="space-y-3 overflow-y-auto px-4 py-4 text-xs leading-relaxed text-slate-700 sm:px-5 sm:text-sm">
          {activeTab === "privacy" && (
            <section className="space-y-2.5">
              <h3 className="text-sm font-bold text-slate-900">{t.legal.privacy.heading}</h3>
              <p>{t.legal.privacy.summary}</p>
              <p>{t.legal.privacy.sessionRetention}</p>
              <p>{t.legal.privacy.telemetryPrivacy}</p>
              <p>{t.legal.privacy.crossBorder}</p>
              <p>{t.legal.privacy.rightsAndDeletion}</p>
            </section>
          )}

          {activeTab === "terms" && (
            <section className="space-y-2.5">
              <h3 className="text-sm font-bold text-slate-900">{t.legal.terms.heading}</h3>
              <p>{t.legal.terms.betaStatus}</p>
              <p>{t.legal.terms.dynamicPrices}</p>
              <p>{t.legal.terms.readOnlyAdvisor}</p>
              <p>{t.legal.terms.nonAffiliation}</p>
            </section>
          )}

          {activeTab === "cookies" && (
            <section className="space-y-2.5">
              <h3 className="text-sm font-bold text-slate-900">{t.legal.cookies.heading}</h3>
              <ul className="list-disc space-y-2 ps-5">
                <li>{t.legal.cookies.sessionCookie}</li>
                <li>{t.legal.cookies.betaCookie}</li>
                <li>{t.legal.cookies.localStorageNotice}</li>
                <li>{t.legal.cookies.noTrackingNotice}</li>
              </ul>
            </section>
          )}

          {activeTab === "contact" && (
            <section className="space-y-2.5">
              <h3 className="text-sm font-bold text-slate-900">{t.legal.contact.heading}</h3>
              {supportEmail ? (
                <p>
                  {t.legal.contact.emailLabel}{" "}
                  <a
                    href={`mailto:${supportEmail}`}
                    dir="ltr"
                    className="font-semibold text-teal-800 underline hover:text-teal-900"
                  >
                    {supportEmail}
                  </a>
                </p>
              ) : (
                <p>{t.legal.contact.unconfiguredNotice}</p>
              )}
              <p>{t.legal.contact.inAppFeedbackNote}</p>
            </section>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-slate-50 px-4 py-3 sm:px-5">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onClearAllData}
              aria-label={t.legal.clearAllDataAria}
              className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-xs font-semibold text-rose-800 transition-colors hover:bg-rose-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-700"
            >
              {t.legal.clearAllDataButton}
            </button>
            {clearDone && (
              <span role="status" className="text-xs font-medium text-emerald-800">
                {t.legal.clearAllDataDone}
              </span>
            )}
          </div>

          <button
            type="button"
            onClick={onClose}
            className="rounded-lg bg-teal-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-teal-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
          >
            {t.legal.modalCloseLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
