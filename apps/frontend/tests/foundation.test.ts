import { describe, expect, it } from "vitest";

import { buildHealthMessage, getFrontendFoundationHealth } from "../src/foundation";

describe("frontend foundation", () => {
  it("consumes the shared health contract", () => {
    const health = getFrontendFoundationHealth();

    expect(health.service).toBe("aiops-diagnosis-agent-backend");
    expect(buildHealthMessage(health)).toBe("aiops-diagnosis-agent-backend 0.1.0 is ok");
  });
});
