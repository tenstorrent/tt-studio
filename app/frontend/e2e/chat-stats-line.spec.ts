// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2027 Tenstorrent AI ULC

import { test, expect } from "@playwright/test";
import { mockBackend } from "./helpers";

// The line under a chat reply, e.g. "TTFT 47 ms · 88.0 tok/s · 150 tokens".
// A reply in one chunk has no time between chunks, so it must not show tok/s.
const text = { content: "Hello there. " };
const noSpeed = /^TTFT \d+ ms · 120 tokens$/;
const cases = [
  { name: "one chunk", deltas: [text], line: noSpeed },
  {
    name: "one chunk with thinking and answer",
    deltas: [{ ...text, reasoning: "Hm. " }],
    line: noSpeed,
  },
  {
    name: "three chunks",
    deltas: [text, text, text],
    line: /^TTFT \d+ ms · \d+\.\d tok\/s · 120 tokens$/,
  },
];

for (const { name, deltas, line } of cases) {
  test(`chat stats line: ${name}`, async ({ page }) => {
    await mockBackend(page);
    await page.route("**/models-api/deployed/", (route) =>
      route.fulfill({
        json: {
          "chat-model-1": {
            model_impl: { model_name: "Test Chat Model", model_type: "chat" },
          },
        },
      })
    );
    await page.route("**/models-api/health/**", (route) =>
      route.fulfill({ json: {} })
    );
    // A routed reply arrives all at once, so stream it from fetch, with a pause
    // after every event.
    const usage = { prompt_tokens: 40, completion_tokens: 120 };
    await page.addInitScript(
      (events) => {
        const realFetch = window.fetch.bind(window);
        window.fetch = async (input, init) => {
          if (!String(input).includes("/models-api/inference/")) {
            return realFetch(input, init);
          }
          const encoder = new TextEncoder();
          const body = new ReadableStream({
            async start(controller) {
              for (const event of events) {
                controller.enqueue(
                  encoder.encode(`data: ${JSON.stringify(event)}\n\n`)
                );
                await new Promise((resolve) => setTimeout(resolve, 20));
              }
              controller.close();
            },
          });
          return new Response(body);
        };
      },
      [
        ...deltas.map((delta) => ({ choices: [{ delta }] })),
        { choices: [], usage },
        { ttft: 0.01, tpot: 0, tokens_decoded: 120 },
      ]
    );

    await page.goto("/chat");
    const box = page.getByRole("textbox", { name: "Message" });
    await box.fill("Hi");
    await box.press("Enter");
    await expect(page.getByText(/^TTFT/)).toHaveText(line);
  });
}
