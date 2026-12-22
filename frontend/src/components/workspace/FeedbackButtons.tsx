"use client";

import type { FeedbackRating } from "@/lib/contracts";
import type { TranslationDictionary } from "@/lib/i18n";

export interface FeedbackButtonsProps {
  rating?: FeedbackRating;
  isPending?: boolean;
  disabled?: boolean;
  errorMessage?: string | null;
  groupLabel?: string;
  onSelect: (rating: FeedbackRating) => void;
  t: TranslationDictionary;
}

/**
 * Accessible thumbs-up / thumbs-down feedback controls for assistant turns
 * and direct search results, with an inline localized alert on failure and zero free-text fields.
 */
export function FeedbackButtons({
  rating,
  isPending = false,
  disabled = false,
  errorMessage = null,
  groupLabel,
  onSelect,
  t,
}: FeedbackButtonsProps) {
  const isDisabled = disabled || isPending;

  return (
    <div className="mt-1 flex flex-col gap-1">
      <div
        role="group"
        aria-label={groupLabel ?? t.workspace.feedback.groupLabel}
        className="inline-flex items-center gap-1.5"
      >
        <button
          type="button"
          aria-label={t.workspace.feedback.thumbsUpLabel}
          aria-pressed={rating === "up"}
          disabled={isDisabled}
          onClick={() => onSelect("up")}
          className={`inline-flex h-7 w-7 items-center justify-center rounded-lg border transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700 disabled:cursor-not-allowed disabled:opacity-60 ${
            rating === "up"
              ? "border-teal-700 bg-teal-50 text-teal-900"
              : "border-slate-200 bg-white text-slate-600 hover:border-slate-300 hover:bg-slate-100"
          }`}
        >
          <svg
            viewBox="0 0 20 20"
            fill="currentColor"
            aria-hidden="true"
            className="h-3.5 w-3.5"
          >
            <path d="M2 10.5a1.5 1.5 0 1 1 3 0v6a1.5 1.5 0 0 1-3 0v-6ZM6 10.333v5.43a2 2 0 0 0 1.106 1.79l.05.025A4 4 0 0 0 8.943 18h5.416a2 2 0 0 0 1.962-1.608l1.2-6A2 2 0 0 0 15.56 8H12V4a2 2 0 0 0-2-2 1 1 0 0 0-1 1v.667a4 4 0 0 1-.8 2.4L6.8 7.933a4 4 0 0 0-.8 2.4Z" />
          </svg>
        </button>

        <button
          type="button"
          aria-label={t.workspace.feedback.thumbsDownLabel}
          aria-pressed={rating === "down"}
          disabled={isDisabled}
          onClick={() => onSelect("down")}
          className={`inline-flex h-7 w-7 items-center justify-center rounded-lg border transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700 disabled:cursor-not-allowed disabled:opacity-60 ${
            rating === "down"
              ? "border-rose-600 bg-rose-50 text-rose-900"
              : "border-slate-200 bg-white text-slate-600 hover:border-slate-300 hover:bg-slate-100"
          }`}
        >
          <svg
            viewBox="0 0 20 20"
            fill="currentColor"
            aria-hidden="true"
            className="h-3.5 w-3.5"
          >
            <path d="M18 9.5a1.5 1.5 0 1 1-3 0v-6a1.5 1.5 0 0 1 3 0v6ZM14 9.667v-5.43a2 2 0 0 0-1.105-1.79l-.05-.025A4 4 0 0 0 11.055 2H5.64a2 2 0 0 0-1.962 1.608l-1.2 6A2 2 0 0 0 4.44 12H8v4a2 2 0 0 0 2 2 1 1 0 0 0 1-1v-.667a4 4 0 0 1 .8-2.4l1.4-1.866a4 4 0 0 0 .8-2.4Z" />
          </svg>
        </button>
      </div>

      {errorMessage && (
        <p role="alert" className="text-[11px] font-medium text-rose-700">
          {errorMessage}
        </p>
      )}
    </div>
  );
}
