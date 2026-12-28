import { describe, expect, it } from "vitest";
import config from "../../vite.config";

// `npm run dev` only works if the page's data requests reach dashboard.py, and it must stay on this machine (QA-5).
describe("dev server settings", () => {
  const server = (config as { server?: { host?: string; proxy?: Record<string, string> } }).server ?? {};

  it("forwards /api and /img to the local dashboard", () => {
    expect(server.proxy?.["/api"]).toBe("http://127.0.0.1:8050");
    expect(server.proxy?.["/img"]).toBe("http://127.0.0.1:8050");
  });

  it("listens on this machine only", () => {
    expect(server.host).toBe("127.0.0.1");
  });
});
