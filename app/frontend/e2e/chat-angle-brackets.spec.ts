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
async function seedSavedChat(page: Page, reply: string) {
  const thread = {
    id: "saved-thread",
    title: PROMPT,
    messages: [
      { id: "saved-user", sender: "user", text: PROMPT },
      {
        id: "saved-assistant",
        sender: "assistant",
        text: reply,
        modelName: MODEL_NAME,
      },
    ],
  };
  await page.addInitScript((saved) => {
    window.localStorage.setItem("chat_threads", JSON.stringify([saved]));
    window.localStorage.setItem("current_thread_index", "0");
  }, thread);
}

/** Split a reply into small deltas, the way a model streams tokens. */
function tokenize(reply: string, size = 3): string[] {
  const tokens: string[] = [];
  for (let i = 0; i < reply.length; i += size) {
    tokens.push(reply.slice(i, i + size));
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
  const box = page.getByRole("textbox", { name: "Message" });
  await expect(box).toBeEnabled();
  await box.fill(prompt);
  await box.press("Enter");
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
  /** Text that must appear in the rendered chat (whitespace-normalised). */
  expected: string[];
  /** Text that must not appear anywhere in the rendered chat. */
  forbidden?: string[];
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

// The page is read as a whole so the assertions do not depend on a test id.
// The prompt that is sent contains none of the strings checked below.
const chatPage = (page: Page) => page.locator("#root");

async function expectRendered(page: Page, scenario: Scenario) {
  for (const text of scenario.expected) {
    await expect(chatPage(page)).toContainText(text);
  }
  for (const text of [...(scenario.forbidden ?? []), "&lt;", "&gt;"]) {
    await expect(chatPage(page)).not.toContainText(text);
  }
}

test.describe("chat replies keep < and >", () => {
  for (const scenario of scenarios) {
    test(scenario.name, async ({ page }) => {
      await mockChatBackend(page);
      await page.goto("/chat");
      await send(page, PROMPT);

      await test.step("while the reply is streaming", async () => {
        await push(
          page,
          scenario.stream ?? tokenize(scenario.reply).map(content)
        );
        // the stream is still open: the composer offers Stop, not Send
        await expect(
          page.getByRole("button", { name: "Stop generating" })
        ).toBeVisible();
        await expectRendered(page, scenario);
      });

      await test.step("once the reply has finished", async () => {
        await page.evaluate(() => window.__chatStream!.end());
        await expect(
          page.getByRole("button", { name: "Stop generating" })
        ).toHaveCount(0);
        await expectRendered(page, scenario);
      });
    });

    test(`${scenario.name}, restored from a saved chat`, async ({ page }) => {
      await mockChatBackend(page);
      await seedSavedChat(page, scenario.reply);
      await page.goto("/chat");
      await expectRendered(page, scenario);
    });
  }
});

test.describe("reasoning blocks still fold away", () => {
  test("a <think> block is shown as thoughts, not as reply text", async ({
    page,
  }) => {
    await mockChatBackend(page);
    await page.goto("/chat");
    await send(page, PROMPT);

    await push(page, [content("<think>Weigh a <= b against c >= d.")]);
    // mid-reasoning: the reply is still empty and the panel says so
    await expect(page.getByText("Thinking…")).toBeVisible();

    await push(page, [content("</think>"), content("Done: a <= b.")]);
    await page.evaluate(() => window.__chatStream!.end());

    const thoughts = page.getByText("Thoughts", { exact: true });
    await expect(thoughts).toBeVisible();
    await expect(chatPage(page)).toContainText("Done: a <= b.");
    await expect(chatPage(page)).not.toContainText("<think>");

    // the reasoning keeps its operators too, behind its toggle
    await thoughts.click();
    await expect(chatPage(page)).toContainText("Weigh a <= b against c >= d.");
  });
});

test.describe("dangerous html in a reply stays inert", () => {
  const reply = [
    "Beware: <script>window.__pwned = true</script>",
    "",
    '<img src="x" onerror="window.__pwned = true">',
    "",
    '<iframe src="javascript:window.__pwned = true"></iframe>',
    "",
    '<a href="x" onclick="window.__pwned = true">click</a>',
    "",
    "```html",
    '<img src="y" onerror="window.__pwned = true">',
    "```",
    "",
    "Still fine: a <= b.",
  ].join("\n");

  // The markup is shown as text, never turned into elements, and nothing ran,
  // including after the broken <img> would have errored.
  async function expectInert(page: Page) {
    await expect(chatPage(page)).toContainText("Still fine: a <= b.");
    await expect(chatPage(page)).toContainText(
      "<script>window.__pwned = true</script>"
    );
    await expect(chatPage(page)).toContainText(
      '<img src="y" onerror="window.__pwned = true">'
    );
    await expect(chatPage(page).locator("script")).toHaveCount(0);
    await expect(chatPage(page).locator("iframe")).toHaveCount(0);
    await expect(chatPage(page).locator("img")).toHaveCount(0);
    await expect(chatPage(page).locator("[onclick]")).toHaveCount(0);
    await page.waitForTimeout(300);
    expect(await page.evaluate(() => window.__pwned)).toBeUndefined();
  }

  test("a streamed reply is not executed or mounted", async ({ page }) => {
    await mockChatBackend(page);
    await page.goto("/chat");
    await send(page, PROMPT);

    await push(page, tokenize(reply, 7).map(content));
    await page.evaluate(() => window.__chatStream!.end());
    await expectInert(page);
  });

  test("a saved reply is not executed or mounted", async ({ page }) => {
    await mockChatBackend(page);
    await seedSavedChat(page, reply);
    await page.goto("/chat");
    await expectInert(page);
  });
});
