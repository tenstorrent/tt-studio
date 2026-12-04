// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend } from "./helpers";

// Regression tests for chat replies losing "<" and ">" (`a <= b` rendering as
// `a = b`, `List<String>` as `ListString`). Each scenario is streamed through
// the real chat page and checked while the stream is still open and once it
// has finished, and then restored from a saved chat.

declare global {
  interface Window {
    __chatStream?: {
      push(chunk: unknown): void;
      end(): void;
    };
    __pwned?: boolean;
  }
}

const MODEL_ID = "chat-model-1";
const MODEL_NAME = "Test Chat Model";
const PROMPT = "Please answer";

async function mockChatBackend(page: Page) {
  await mockBackend(page);
  // Skip the first-visit guided tours, whose overlay would cover the page.
  await page.addInitScript(() => {
    window.localStorage.setItem("tourCompleted:onboarding", "true");
    window.localStorage.setItem("tourCompleted:deploy-model", "true");
  });
  await page.route("**/docker-api/status/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        [MODEL_ID]: {
          name: MODEL_NAME,
          status: "running",
          health: "healthy",
          create: "",
          image_id: "",
          image_name: "test/chat-model",
          port_bindings: {},
          networks: {},
          model_type: "chat",
        },
      }),
    })
  );
  await page.route("**/models-api/deployed/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        [MODEL_ID]: {
          model_impl: {
            model_name: MODEL_NAME,
            hf_model_id: "test/chat-model",
            model_type: "chat",
          },
        },
      }),
    })
  );
  await page.route("**/models-api/health/**", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: "{}" })
  );
  // The reply stream is driven from the test: chunks are pushed one at a time
  // and the stream stays open until the test ends it, so the page can be
  // inspected mid-stream. Route fulfilment can only deliver a finished body.
  await page.addInitScript(() => {
    const realFetch = window.fetch.bind(window);
    const encoder = new TextEncoder();
    window.fetch = (input, init) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof Request
            ? input.url
            : String(input);
      if (!url.includes("/models-api/inference/")) {
        return realFetch(input, init);
      }
      let controller!: ReadableStreamDefaultController<Uint8Array>;
      const body = new ReadableStream<Uint8Array>({
        start(c) {
          controller = c;
        },
      });
      window.__chatStream = {
        push: (chunk) =>
          controller.enqueue(
            encoder.encode(`data: ${JSON.stringify(chunk)}\n\n`)
          ),
        end: () => {
          controller.enqueue(encoder.encode("data: [DONE]\n\n"));
          controller.close();
        },
      };
      return Promise.resolve(
        new Response(body, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        })
      );
    };
  });
}

/** Start the app with a chat already saved, as if the page were reopened. */
async function seedSavedChat(page: Page, savedReply: string) {
  const thread = {
    id: "saved-thread",
    title: PROMPT,
    messages: [
      { id: "saved-user", sender: "user", text: PROMPT },
      {
        id: "saved-assistant",
        sender: "assistant",
        text: savedReply,
        modelName: MODEL_NAME,
      },
    ],
  };
  await page.addInitScript((saved) => {
    window.localStorage.setItem("chat_threads", JSON.stringify([saved]));
    window.localStorage.setItem("current_thread_index", "0");
  }, thread);
}

/**
 * Open the chat for the deployed model. The page learns which model to talk to
 * from the router state that the models page attaches when it navigates here,
 * so the state is set the same way.
 */
async function openChat(page: Page) {
  await page.goto("/");
  await page.evaluate(
    ({ id, name }) => {
      window.history.pushState(
        { usr: { containerID: id, modelName: name }, key: "pw-chat", idx: 1 },
        "",
        "/chat"
      );
      window.dispatchEvent(
        new PopStateEvent("popstate", { state: window.history.state })
      );
    },
    { id: MODEL_ID, name: MODEL_NAME }
  );
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByRole("textbox", { name: "Chat input" })).toBeVisible();
}

/** Split a reply into small deltas, the way a model streams tokens. */
function tokenize(text: string, size = 3): string[] {
  const tokens: string[] = [];
  for (let i = 0; i < text.length; i += size) {
    tokens.push(text.slice(i, i + size));
  }
  return tokens;
}

const content = (text: string) => ({ choices: [{ delta: { content: text } }] });
const reasoning = (text: string) => ({
  choices: [{ delta: { reasoning_content: text } }],
});

async function send(page: Page, prompt: string) {
  await page.evaluate(() => {
    window.__chatStream = undefined;
  });
  await page.getByRole("textbox", { name: "Chat input" }).fill(prompt);
  await page.getByRole("button", { name: "Generate response" }).click();
  await page.waitForFunction(() => window.__chatStream !== undefined);
}

async function push(page: Page, chunks: unknown[]) {
  for (const chunk of chunks) {
    await page.evaluate((c) => window.__chatStream!.push(c), chunk);
  }
}

interface Scenario {
  name: string;
  /** The reply as the chat holds it once it has arrived. */
  reply: string;
  /** How it streams in, one SSE event each. Defaults to small content deltas. */
  stream?: unknown[];
  /** Text that must appear in the reply (whitespace-normalised). */
  expected: string[];
  /** Text that must not appear anywhere in the reply. */
  forbidden?: string[];
  /**
   * Only check the saved chat, not the live reply. A syntax-highlighted code
   * block re-highlights on every streamed chunk and the results can land out
   * of order, so a block in a live reply may show a stale, shorter copy of its
   * code. A saved chat renders each block once.
   */
  savedOnly?: boolean;
}

const scenarios: Scenario[] = [
  {
    name: "comparison operators in prose",
    reply:
      "Since a <= b and a >= b both hold, a equals b. Also x < y and y > z.",
    expected: ["a <= b and a >= b both hold", "x < y and y > z."],
  },
  {
    name: "a bare < or > in prose",
    reply: "Use < to open and > to close.",
    expected: ["Use < to open and > to close."],
  },
  {
    name: "operators and generics in inline code",
    reply: "Try `a <= b`, `a >= b`, `List<String>` and `Vec<u8>` here.",
    expected: ["a <= b", "a >= b", "List<String>", "Vec<u8>"],
  },
  {
    name: "fenced code blocks",
    reply: [
      "Java:",
      "",
      "```java",
      "if (x < 3 && y > 2) {",
      "  List<String> names = new ArrayList<>();",
      "}",
      "```",
      "",
      "Rust:",
      "",
      "```rust",
      "let bytes: Vec<u8> = Vec::new();",
      "assert!(a <= b && b >= c);",
      "```",
      "",
      "HTML:",
      "",
      "```html",
      "<div>hi</div>",
      "```",
    ].join("\n"),
    expected: [
      "if (x < 3 && y > 2) {",
      "List<String> names = new ArrayList<>();",
      "let bytes: Vec<u8> = Vec::new();",
      "assert!(a <= b && b >= c);",
      "<div>hi</div>",
    ],
    savedOnly: true,
  },
  {
    name: "a fenced block without a language",
    reply: "```\nwhile (i <= n) { i++; } // n >= 1\n```",
    expected: ["while (i <= n) { i++; } // n >= 1"],
  },
  {
    name: "html written out in prose",
    reply: "Wrap it like <div>hi</div> or <b>bold</b>.",
    expected: ["Wrap it like <div>hi</div> or <b>bold</b>."],
  },
  {
    name: "a chunk boundary right after a <",
    reply: "Check a <= b and c >= d, then e < f.",
    stream: ["Check a <", "= b and c >", "= d, then e <", " f."].map(content),
    expected: ["Check a <= b and c >= d, then e < f."],
  },
  {
    name: "operators inside a reasoning block and in the answer",
    reply: "<think>Need a <= b first, then c > d.</think>The answer is a <= b.",
    expected: ["The answer is a <= b."],
    forbidden: ["<think>", "</think>"],
  },
  {
    name: "operators inside the reasoning channel and in the answer",
    reply: "<think>Compare a <= b, then c >= d.</think>Final: a <= b.",
    stream: [
      ...tokenize("Compare a <= b, then c >= d.").map(reasoning),
      ...tokenize("Final: a <= b.").map(content),
    ],
    expected: ["Final: a <= b."],
    forbidden: ["<think>", "</think>"],
  },
];

/** The assistant's reply: the last message bubble on the page. */
const reply = (page: Page) => page.locator(".chat-bubble").last();

async function expectRendered(page: Page, scenario: Scenario) {
  for (const text of scenario.expected) {
    await expect(reply(page)).toContainText(text);
  }
  for (const text of [...(scenario.forbidden ?? []), "&lt;", "&gt;"]) {
    await expect(reply(page)).not.toContainText(text);
  }
}

test.describe("chat replies keep < and >", () => {
  for (const scenario of scenarios) {
    if (!scenario.savedOnly) {
      test(scenario.name, async ({ page }) => {
        await mockChatBackend(page);
        await openChat(page);
        await send(page, PROMPT);

        await test.step("while the reply is streaming", async () => {
          await push(
            page,
            scenario.stream ?? tokenize(scenario.reply).map(content)
          );
          // the stream is still open: the composer offers Stop, not Send
          await expect(
            page.getByRole("button", { name: "Stop generation" })
          ).toBeVisible();
          await expectRendered(page, scenario);
        });

        await test.step("once the reply has finished", async () => {
          await page.evaluate(() => window.__chatStream!.end());
          await expect(
            page.getByRole("button", { name: "Stop generation" })
          ).toHaveCount(0);
          await expectRendered(page, scenario);
        });
      });
    }

    test(`${scenario.name}, restored from a saved chat`, async ({ page }) => {
      await mockChatBackend(page);
      await seedSavedChat(page, scenario.reply);
      await openChat(page);
      await expectRendered(page, scenario);
    });
  }
});

test.describe("reasoning blocks still fold away", () => {
  test("a <think> block is shown as thinking, not as reply text", async ({
    page,
  }) => {
    await mockChatBackend(page);
    await openChat(page);
    await send(page, PROMPT);

    await push(page, [content("<think>Weigh a <= b against c >= d.")]);
    // mid-reasoning: the panel says so and shows the reasoning so far
    await expect(page.getByText("Thinking...")).toBeVisible();
    await expect(reply(page)).toContainText("Weigh a <= b against c >= d.");

    await push(page, [content("</think>"), content("Done: a <= b.")]);
    await page.evaluate(() => window.__chatStream!.end());

    await expect(reply(page)).toContainText("Done: a <= b.");
    await expect(reply(page)).not.toContainText("<think>");
    await expect(reply(page)).not.toContainText("Weigh a");

    // the reasoning keeps its operators too, behind its toggle
    await page
      .getByRole("button", { name: "▶ Show thinking process" })
      .click();
    await expect(reply(page)).toContainText("Weigh a <= b against c >= d.");
  });
});

test.describe("dangerous html in a reply stays inert", () => {
  const prose = [
    "Beware: <script>window.__pwned = true</script>",
    "",
    '<img src="x" onerror="window.__pwned = true">',
    "",
    '<iframe src="javascript:window.__pwned = true"></iframe>',
    "",
    '<a href="x" onclick="window.__pwned = true">click</a>',
    "",
    "```",
    '<img src="y" onerror="window.__pwned = true">',
    "```",
  ];
  const highlighted = [
    "```html",
    '<img src="z" onerror="window.__pwned = true">',
    "```",
  ];
  const closing = ["", "Still fine: a <= b."];

  // The markup is shown as text, never turned into elements, and nothing ran,
  // including after the broken <img> would have errored.
  async function expectInert(page: Page) {
    await expect(reply(page)).toContainText("Still fine: a <= b.");
    await expect(reply(page)).toContainText(
      "<script>window.__pwned = true</script>"
    );
    await expect(reply(page)).toContainText(
      '<img src="y" onerror="window.__pwned = true">'
    );
    await expect(reply(page).locator("script")).toHaveCount(0);
    await expect(reply(page).locator("iframe")).toHaveCount(0);
    await expect(reply(page).locator("img")).toHaveCount(0);
    await expect(reply(page).locator("[onclick]")).toHaveCount(0);
    await page.waitForTimeout(300);
    expect(await page.evaluate(() => window.__pwned)).toBeUndefined();
  }

  test("a streamed reply is not executed or mounted", async ({ page }) => {
    await mockChatBackend(page);
    await openChat(page);
    await send(page, PROMPT);

    const streamed = [...prose, ...closing].join("\n");
    await push(page, tokenize(streamed, 7).map(content));
    await page.evaluate(() => window.__chatStream!.end());
    await expectInert(page);
  });

  test("a saved reply, with a highlighted block, is not executed or mounted", async ({
    page,
  }) => {
    await mockChatBackend(page);
    const saved = [...prose, "", ...highlighted, ...closing].join("\n");
    await seedSavedChat(page, saved);
    await openChat(page);
    await expectInert(page);
    await expect(reply(page)).toContainText(
      '<img src="z" onerror="window.__pwned = true">'
    );
  });
});
