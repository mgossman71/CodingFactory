import { afterEach, describe, expect, it, vi } from "vitest";
import { api, STATE_COLORS } from "../src/api";

describe("api constants", () => {
  it("has a color for every project state", () => {
    const states = [
      "IDEA", "DISCOVERY", "AWAITING_INPUT", "AWAITING_APPROVAL", "PLANNING",
      "COMPLETED", "FAILED", "CANCELLED",
    ] as const;
    for (const s of states) expect(STATE_COLORS[s]).toBeTruthy();
  });
});

describe("state helpers", () => {
  it("state names round-trip with underscores", () => {
    const s = "AWAITING_APPROVAL";
    expect(s.replaceAll("_", " ")).toBe("AWAITING APPROVAL");
  });
});

describe("lifecycle api", () => {
  it("exposes restart, deleteProject, and renameProject", () => {
    expect(typeof api.restart).toBe("function");
    expect(typeof api.deleteProject).toBe("function");
    expect(typeof api.renameProject).toBe("function");
  });
});

describe("setHandoffStepDone", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("accepts the server's empty 204 reply", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api.setHandoffStepDone("p1", "task-1", true)).resolves.toBeUndefined();
    expect(fetchMock.mock.calls[0][0]).toBe("/api/projects/p1/handoff/steps/task-1/done");
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: "PUT", body: '{"done":true}' });
  });
});
