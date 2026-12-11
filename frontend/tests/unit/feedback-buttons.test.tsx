import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ChatThread } from "@/components/workspace/ChatThread";
import { FeedbackButtons } from "@/components/workspace/FeedbackButtons";
import type { ChatMessageItem } from "@/lib/contracts";
import { getDictionary } from "@/lib/i18n";

describe("FeedbackButtons & ChatThread gating (T1.9, T3.8)", () => {
  it("renders accessible thumbs controls with zero free-text inputs and disables while pending", async () => {
    const user = userEvent.setup();
    const tEn = getDictionary("en");
    const onSelect = vi.fn();

    const { rerender } = render(<FeedbackButtons rating={undefined} onSelect={onSelect} t={tEn} />);

    const group = screen.getByRole("group", { name: tEn.workspace.feedback.groupLabel });
    expect(group).toBeInTheDocument();
    expect(document.querySelectorAll("input, textarea")).toHaveLength(0);

    const upButton = screen.getByRole("button", { name: tEn.workspace.feedback.thumbsUpLabel });
    const downButton = screen.getByRole("button", { name: tEn.workspace.feedback.thumbsDownLabel });
    expect(upButton).toHaveAttribute("aria-pressed", "false");
    expect(downButton).toHaveAttribute("aria-pressed", "false");
    expect(upButton).not.toBeDisabled();

    // Verify keyboard navigation & activation
    await user.tab();
    expect(upButton).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(onSelect).toHaveBeenCalledWith("up");

    await user.tab();
    expect(downButton).toHaveFocus();
    await user.keyboard(" ");
    expect(onSelect).toHaveBeenCalledWith("down");

    rerender(
      <FeedbackButtons
        rating="up"
        isPending={true}
        errorMessage={tEn.workspace.feedback.errorText}
        onSelect={onSelect}
        t={tEn}
      />,
    );

    expect(upButton).toHaveAttribute("aria-pressed", "true");
    expect(downButton).toHaveAttribute("aria-pressed", "false");
    expect(upButton).toBeDisabled();
    expect(downButton).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent(tEn.workspace.feedback.errorText);
  });

  it("only shows feedback buttons on assistant messages with a requestId", () => {
    const tAr = getDictionary("ar");
    const onSubmitFeedback = vi.fn();
    const messages: ChatMessageItem[] = [
      {
        id: "user-1",
        role: "user",
        content: "أريد سماعة أنكر",
        createdAtIso: "2026-12-11T10:00:00Z",
        requestId: "req-user-ignored",
      },
      {
        id: "assistant-no-req",
        role: "assistant",
        content: "رسالة بدون معرف طلب",
        createdAtIso: "2026-12-11T10:00:01Z",
      },
      {
        id: "assistant-with-req",
        role: "assistant",
        content: "إليك أفضل 3 عروض موثقة.",
        createdAtIso: "2026-12-11T10:00:02Z",
        requestId: "req-turn-1",
        feedback: "down",
      },
    ];

    render(
      <ChatThread
        messages={messages}
        isLoading={false}
        t={tAr}
        onSubmitFeedback={onSubmitFeedback}
      />,
    );

    const groups = screen.getAllByRole("group", { name: tAr.workspace.feedback.groupLabel });
    expect(groups).toHaveLength(1);

    const downBtn = screen.getByRole("button", { name: tAr.workspace.feedback.thumbsDownLabel });
    const upBtn = screen.getByRole("button", { name: tAr.workspace.feedback.thumbsUpLabel });
    expect(downBtn).toHaveAttribute("aria-pressed", "true");
    expect(upBtn).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(upBtn);
    expect(onSubmitFeedback).toHaveBeenCalledWith(messages[2], "up");
  });
});
