"use client";

import { useState, type FormEvent } from "react";

import { useShopSession } from "@/context/ShopSessionContext";
import { ApiClientError, unlockBetaAccess } from "@/lib/api";

/**
 * Bilingual (Arabic RTL / English LTR) Closed-Beta Invite Gate modal (`F-98`).
 * Shown ONLY when `/api/beta-access` reports `{ enabled: true, authorized: false }`.
 */
export function BetaAccessGate() {
  const { betaAccess, markBetaAuthorized, language, setLanguage, t } = useShopSession();
  const [inviteCode, setInviteCode] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  if (!betaAccess.enabled || betaAccess.authorized) {
    return null;
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isSubmitting) {
      return;
    }

    const trimmedCode = inviteCode.trim();
    if (!trimmedCode) {
      setErrorMessage(t.betaGate.errorCodeRequired);
      return;
    }
    if (!acknowledged) {
      setErrorMessage(t.betaGate.errorAckRequired);
      return;
    }

    setIsSubmitting(true);
    setErrorMessage(null);
    try {
      const result = await unlockBetaAccess({
        invite_code: trimmedCode,
        beta_acknowledged: true,
      });
      if (result.authorized) {
        setInviteCode("");
        markBetaAuthorized();
      } else {
        setErrorMessage(t.betaGate.errorInvalidCode);
      }
    } catch (err) {
      if (
        err instanceof ApiClientError &&
        (err.status === 403 || err.errorCode === "beta_invite_invalid")
      ) {
        setErrorMessage(t.betaGate.errorInvalidCode);
      } else if (
        err instanceof ApiClientError &&
        err.errorCode === "beta_acknowledgement_required"
      ) {
        setErrorMessage(t.betaGate.errorAckRequired);
      } else {
        setErrorMessage(t.betaGate.errorGeneric);
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/70 p-4 backdrop-blur-xs">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="beta-access-gate-title"
        className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white p-5 shadow-2xl sm:p-6"
      >
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center rounded-full border border-teal-200 bg-teal-50 px-2.5 py-0.5 text-xs font-bold text-teal-900">
            {t.betaGate.badge}
          </span>
          <button
            type="button"
            onClick={() => setLanguage(language === "ar" ? "en" : "ar")}
            aria-label={t.shell.languageToggleLabel}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
          >
            {t.shell.switchToLanguageLabel}
          </button>
        </div>

        <h2 id="beta-access-gate-title" className="mt-3 text-lg font-bold text-slate-900">
          {t.betaGate.title}
        </h2>
        <p className="mt-1 text-xs leading-relaxed text-slate-600 sm:text-sm">
          {t.betaGate.subtitle}
        </p>

        <form onSubmit={(e) => void handleSubmit(e)} className="mt-4 space-y-4" noValidate>
          <div className="space-y-1.5">
            <label
              htmlFor="beta-invite-code-input"
              className="block text-xs font-semibold text-slate-800"
            >
              {t.betaGate.inviteCodeLabel}
            </label>
            <input
              id="beta-invite-code-input"
              type="password"
              dir="ltr"
              autoComplete="one-time-code"
              value={inviteCode}
              onChange={(event) => {
                setInviteCode(event.target.value);
                if (errorMessage) {
                  setErrorMessage(null);
                }
              }}
              placeholder={t.betaGate.inviteCodePlaceholder}
              disabled={isSubmitting}
              className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-700 focus:outline-none focus:ring-2 focus:ring-teal-700/20 disabled:opacity-60"
            />
          </div>

          <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs leading-relaxed text-slate-800">
            <input
              type="checkbox"
              checked={acknowledged}
              onChange={(event) => {
                setAcknowledged(event.target.checked);
                if (errorMessage) {
                  setErrorMessage(null);
                }
              }}
              disabled={isSubmitting}
              className="mt-0.5 h-4 w-4 shrink-0 rounded border-slate-300 text-teal-700 focus:ring-teal-700"
            />
            <span>{t.betaGate.acknowledgementLabel}</span>
          </label>

          <p className="text-[11px] leading-relaxed text-slate-500">
            {t.betaGate.disclosureSummary}
          </p>

          {errorMessage && (
            <p
              role="alert"
              className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-800"
            >
              {errorMessage}
            </p>
          )}

          <button
            type="submit"
            disabled={isSubmitting}
            className="inline-flex w-full items-center justify-center rounded-xl bg-teal-700 px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-teal-800 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
          >
            {isSubmitting ? t.betaGate.submittingButton : t.betaGate.submitButton}
          </button>
        </form>
      </div>
    </div>
  );
}
