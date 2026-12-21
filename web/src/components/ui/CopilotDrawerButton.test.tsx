import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CopilotDrawerButton } from "./CopilotDrawerButton";

describe("CopilotDrawerButton", () => {
  it("is an icon-first accessible launcher with a tooltip", () => {
    const onClick = vi.fn();
    render(<CopilotDrawerButton onClick={onClick} label="Ask about this page" />);
    const button = screen.getByRole("button", { name: "Ask about this page" });
    expect(button).toHaveClass("button", "button-ai", "copilot-drawer-trigger");
    expect(button).not.toHaveClass("copilot-drawer-trigger-floating");
    expect(button).toHaveAttribute("title", "Ask about this page");
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledOnce();
  });

  it("supports an opt-in floating launcher", () => {
    render(<CopilotDrawerButton onClick={vi.fn()} floating />);
    expect(screen.getByRole("button", { name: "Ask Operations Copilot" }))
      .toHaveClass("copilot-drawer-trigger-floating");
  });

  it("focuses the activated launcher before opening the drawer", () => {
    const onClick = vi.fn(() => expect(screen.getByRole("button", { name: "Ask about this page" })).toHaveFocus());
    render(<><button type="button">Other control</button><CopilotDrawerButton onClick={onClick} label="Ask about this page" /></>);
    screen.getByRole("button", { name: "Other control" }).focus();
    fireEvent.click(screen.getByRole("button", { name: "Ask about this page" }));
    expect(onClick).toHaveBeenCalledOnce();
  });
});
