import { describe, it, expect } from "vitest";
import { speedFor } from "./SpeedField";

describe("speedFor", () => {
  const models = [
    { id: "gpt-6.2-sol", speeds: ["fast", "ultrafast"] },
    { id: "gpt-6-luna", speeds: ["fast"] },
    { id: "gpt-5.6-luna" },
  ] as any;

  it("keeps a speed the new model offers", () => {
    expect(speedFor(models, "gpt-6-luna", "fast")).toBe("fast");
  });

  it("drops a speed the new model lacks", () => {
    expect(speedFor(models, "gpt-6-luna", "ultrafast")).toBeNull();
    expect(speedFor(models, "gpt-5.6-luna", "fast")).toBeNull();
  });

  it("keeps the speed while the model list is still loading", () => {
    expect(speedFor(undefined, "gpt-6-luna", "ultrafast")).toBe("ultrafast");
  });
});
