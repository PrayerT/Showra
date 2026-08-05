import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import App from "./App";

afterEach(() => {
  vi.unstubAllGlobals();
});

test("renders the phase-zero shell and reports a healthy API", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify({ status: "ok", service: "showra-growth-api", phase: "0" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
  );

  render(<App />);

  expect(screen.getByRole("heading", { name: "Growth 工程基线" })).toBeTruthy();
  expect(screen.getByRole("navigation", { name: "Growth 主导航" })).toBeTruthy();
  await waitFor(() => {
    expect(screen.getByText("Growth API 运行正常")).toBeTruthy();
  });
});
