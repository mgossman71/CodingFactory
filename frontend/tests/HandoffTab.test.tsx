// @vitest-environment jsdom
/** Build prompt tab: bundle actions, and the size warning on the single prompt (D-048). */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import HandoffTab from "../src/components/HandoffTab";
import { api } from "../src/api";
import { copyText } from "../src/clipboard";

vi.mock("../src/api", () => ({
  api: {
    handoffText: vi.fn(),
    bundleStartText: vi.fn(),
    handoffSteps: vi.fn(),
    handoffStepText: vi.fn(),
    setHandoffStepDone: vi.fn(),
    handoffUrl: (id: string) => `/api/projects/${id}/handoff`,
    bundleUrl: (id: string) => `/api/projects/${id}/handoff/bundle`,
  },
}));
vi.mock("../src/clipboard", () => ({ copyText: vi.fn() }));

const show = () => render(<HandoffTab projectId="p1" state="COMPLETED" version={1} />);

beforeEach(() => {
  vi.mocked(api.handoffText).mockResolvedValue("FULL PROMPT");
  vi.mocked(api.bundleStartText).mockResolvedValue("STARTER");
  vi.mocked(api.handoffSteps).mockResolvedValue([
    { key: "task-1", number: 1, kind: "build", title: "Task 1: Scaffold", note: "", size: 14_000, done: false },
    { key: "check-0-ab", number: 2, kind: "verify", title: "Check S04-send", note: "no task cites this, look for gaps", size: 5_000, done: false },
  ]);
  vi.mocked(api.handoffStepText).mockImplementation(async (_id, n) => `STEP ${n} PROMPT`);
  vi.mocked(copyText).mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("HandoffTab steps", () => {
  it("shows and copies a step's prompt in the app, loading it only when opened", async () => {
    const { rerender } = show();
    const step = await screen.findByRole("button", { name: /Task 1: Scaffold/ });
    expect(screen.getByText(/no task cites this/)).toBeTruthy();
    expect(api.handoffStepText).not.toHaveBeenCalled();

    fireEvent.click(step);
    const shown = await screen.findByText("STEP 1 PROMPT");
    fireEvent.click(screen.getByText("Copy step 1"));
    await screen.findByText("Copied");
    expect(vi.mocked(copyText).mock.calls).toEqual([["STEP 1 PROMPT"]]);

    // The page's periodic refresh must not disturb what is being read.
    rerender(<HandoffTab projectId="p1" state="COMPLETED" version={2} />);
    expect(screen.getByText("STEP 1 PROMPT")).toBe(shown);
    expect(api.handoffStepText).toHaveBeenCalledTimes(1);

    fireEvent.click(step);
    expect(screen.queryByText("STEP 1 PROMPT")).toBeNull();
  });

  it("ticks steps off, saves them, and points at the next one", async () => {
    vi.mocked(api.setHandoffStepDone).mockResolvedValue(undefined);
    show();
    const box = (await screen.findByLabelText("Step 1 done")) as HTMLInputElement;
    expect(screen.getByText("0 of 2 steps done")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Task 1.*Next/ })).toBeTruthy();
    fireEvent.click(box);
    await waitFor(() => expect(box.disabled).toBe(false));
    expect(api.setHandoffStepDone).toHaveBeenCalledWith("p1", "task-1", true);
    expect(box.checked).toBe(true);
    expect(screen.getByText("1 of 2 steps done")).toBeTruthy();
    expect(screen.getByRole("button", { name: /S04-send.*Next/ })).toBeTruthy();
    expect(api.handoffStepText).not.toHaveBeenCalled(); // ticking does not open the step
  });

  it("unticks the step again when saving fails", async () => {
    vi.mocked(api.setHandoffStepDone).mockRejectedValue(new Error("500"));
    show();
    const box = (await screen.findByLabelText("Step 1 done")) as HTMLInputElement;
    fireEvent.click(box);
    await screen.findByText(/Could not save step 1/);
    expect(box.checked).toBe(false);
  });

  it("offers a retry when the steps or a prompt fail to load", async () => {
    vi.mocked(api.handoffSteps).mockRejectedValueOnce(new Error("502"));
    vi.mocked(api.handoffStepText).mockRejectedValueOnce(new Error("503"));
    show();
    fireEvent.click(await screen.findByText("Try again"));
    fireEvent.click(await screen.findByRole("button", { name: /Task 1: Scaffold/ }));
    await screen.findByText(/503/);
    fireEvent.click(screen.getByText("Try again"));
    await screen.findByText("STEP 1 PROMPT");
  });
});

describe("HandoffTab", () => {
  it("offers the bundle download and copies the starter prompt, not the full one", async () => {
    show();
    expect(screen.getByText("Download bundle (.zip)").getAttribute("href")).toBe("/api/projects/p1/handoff/bundle");
    const button = screen.getByText("Copy starter prompt") as HTMLButtonElement;
    expect(button.disabled).toBe(true); // nothing to copy until it has loaded
    await waitFor(() => expect(button.disabled).toBe(false));
    fireEvent.click(button);
    await screen.findByText("Copied");
    expect(vi.mocked(copyText).mock.calls).toEqual([["STARTER"]]);
  });

  it("warns when the single prompt is large", async () => {
    vi.mocked(api.handoffText).mockResolvedValue("x".repeat(192_000));
    show();
    expect((await screen.findByRole("alert")).textContent).toMatch(/Use the steps above instead/);
    expect(screen.getByText(/192 KB, roughly 48k tokens/)).toBeTruthy();
  });

  it("does not warn about a small prompt", async () => {
    show();
    await screen.findByText("FULL PROMPT");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps the same prompt element on screen through refreshes, even failed ones", async () => {
    const { rerender } = show();
    const shown = await screen.findByText("FULL PROMPT");
    shown.scrollTop = 120;
    const refresh = (version: number) =>
      rerender(<HandoffTab projectId="p1" state="COMPLETED" version={version} />);

    vi.mocked(api.handoffText).mockReturnValue(new Promise(() => {})); // still loading
    refresh(2);
    expect(screen.getByText("FULL PROMPT")).toBe(shown);

    vi.mocked(api.handoffText).mockRejectedValue(new Error("502"));
    vi.mocked(api.bundleStartText).mockRejectedValue(new Error("502"));
    refresh(3);
    await waitFor(() => expect(api.handoffText).toHaveBeenCalledTimes(3));
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.getByText("FULL PROMPT")).toBe(shown);
    expect(shown.scrollTop).toBe(120);
    expect(screen.queryByText(/Could not load/)).toBeNull();
    expect((screen.getByText("Copy starter prompt") as HTMLButtonElement).disabled).toBe(false);
  });

  it("keeps the single prompt usable when the starter prompt fails to load", async () => {
    vi.mocked(api.bundleStartText).mockRejectedValue(new Error("500"));
    show();
    await screen.findByText(/Could not load the starter prompt/);
    fireEvent.click(await screen.findByText("Copy full prompt"));
    await screen.findByText("Copied");
    expect(vi.mocked(copyText).mock.calls).toEqual([["FULL PROMPT"]]);
  });
});
