// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

// A 48x48 PNG and a one second 64x64 WebM (Chromium has no H.264), so the
// generated media is real enough to decode without a model server.
const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAYAAABXAvmHAAAACXBIWXMAAAABAAAAAQBPJcTWAAACOElEQVR4nNVY63nDMAgE7NE6TAfpwF3AoryUyLHyaH444NafZEsWHBwntfj9+/XTELYGvLG2yFt/buOztrB/5mEefOhaiZEAmAGRG7P4hHJLi97KONu4vJdfb9nb1uexfdg+AkDcWQhQuupTtBytvG/qt/5wtPKedB77eP9OwGjvdBCrOE8WSY7IawbEWxoi3TN0iPzwnc5vaBP4XACSAev1oMelodRAq/s6RADTDNkEzVRkSPBscCIIo1DnPWFEe8J7rw/w2/wEJnfUbzQOWf/MojYKic0F2HlsPB94v6uPCe8VOg7f2XyZdxaIaxE7FQ68z65MXsRXJxcxfox8YmXyIt4XsEe+iDIphejGweUyWkCZlEJLT70VJV6oUUKZLAOEE2oUUSY9Cy2XyA/GqyiTUEh8vUuP/MrkO3EEm8aRIsq0P07fdzCtMq2y9EITQ1WUyTKgKTXnhuKsokxxnD4ar6JMSiHSZXvan9MjlzLZPjDyvsXSVZTJd+KJoSrKZGehNqS4876KMmkRE0yMV1EmoRAus0WqKFOcha7pbEOaKyiT/038oMCyK5PvxIOhzvsqymQb2Yz3VZRptUAYDSeRL6BMa+/4fyceL5JRmdbxwfaEm/RBcmXaAdDZfV+ooky3AMzNSsp0ABB2yijTFICBKKJMdwHoVUGZHgIIEKmV6SkASK5MrwBIrUwvAQg7KZXpZQAGIqEy/QuAXtmU6d8AAkQaZXoLACRSpncBpFGmtwGEnY8r0x/XXrtbwnP8VAAAAABJRU5ErkJggg==",
  "base64"
);
const WEBM = Buffer.from(
  "GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAJrEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHWTbuMU6uEElTDZ1OsggEyTbuMU6uEHFO7a1OsggJV7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmsCrXsYMPQkBNgIxMYXZmNjMuMS4xMDJXQYxMYXZmNjMuMS4xMDJEiYhAj0AAAAAAABZUrmvXrgEAAAAAAABO14EBc8WI/opkslu/cTqcgQAitZyDdW5kiIEAhoVWX1ZQOIOBASPjg4QL68IA4JCwgUC6gUCagQJVsIRVuYEBVe6BAOwBAAAAAAAAAgAAElTDZ/pzc59jwIBnyJlFo4dFTkNPREVSRIeMTGF2ZjYzLjEuMTAyc3PVY8CLY8WI/opkslu/cTpnyKBFo4dFTkNPREVSRIeTTGF2YzYzLjEuMTAyIGxpYnZweGfIoUWjiERVUkFUSU9ORIeTMDA6MDA6MDEuMDAwMDAwMDAwAB9DtnVAnueBAKO5gQAAgBADAJ0BKkAAQAAARwiFhYiFhIgCAgJ08luctA92YwC4X4D+xO//3gL//3gL//3gL/7v/Y0Ao5aBAMgA0QEABxDsABgAGFgv9AAIjoAAo5aBAZAA0QEABxDsABgAGFgv9AAIjoAAo5aBAlgA0QEABxDsABgAGFgv9AAIjoAAo5aBAyAA0QEABxDsABgAGFgv9AAIjoAAHFO7a5G7j7OBALeK94EB8YIBsfCBAw==",
  "base64"
);

const json = (body: unknown) => ({
  status: 200,
  contentType: "application/json",
  body: JSON.stringify(body),
});

const deployedModel = (name: string, hfModelId: string, modelType: string) => ({
  model_impl: {
    model_name: name,
    hf_model_id: hfModelId,
    model_type: modelType,
  },
});

// What the backend reports as deployed. Only models whose health probe answers
// 200 may show up in a picker, and only those of the page's own type.
const DEPLOYED = {
  "img-1": deployedModel(
    "Stable Diffusion 3.5",
    "stabilityai/stable-diffusion-3.5-large",
    "IMAGE_GENERATION"
  ),
  "img-warming": deployedModel(
    "SDXL (warming up)",
    "stabilityai/stable-diffusion-xl-base-1.0",
    "IMAGE_GENERATION"
  ),
  "vid-1": deployedModel(
    "Wan2.2 T2V",
    "Wan-AI/Wan2.2-T2V-A14B",
    "VIDEO_GENERATION"
  ),
  "chat-1": deployedModel("Llama 3.1 8B", "meta-llama/Llama-3.1-8B", "CHAT"),
};

async function mockModels(
  page: Page,
  deployed: object = DEPLOYED,
  delayMs = 0
) {
  await page.route("**/models-api/deployed/", async (route) => {
    if (delayMs) await new Promise((resolve) => setTimeout(resolve, delayMs));
    await route.fulfill(json(deployed));
  });
  await page.route(/\/models-api\/health\//, (route) => {
    const warming = route.request().url().includes("img-warming");
    return route.fulfill({ status: warming ? 202 : 200, body: "" });
  });
}

const mockImageEndpoint = (page: Page, onRequest?: (body: string) => void) =>
  page.route("**/models-api/image-generation/", (route) => {
    onRequest?.(route.request().postData() ?? "");
    return route.fulfill({ status: 200, contentType: "image/png", body: PNG });
  });

// Leave the page through the app's own navigation, so the in-memory state the
// pages keep survives exactly as it does for a user, then come back.
async function leaveAndReturn(page: Page) {
  await page
    .getByRole("navigation")
    .getByRole("link", { name: "Hardware" })
    .click();
  await expect(page.getByRole("button", { name: "Re-scan" })).toBeVisible();
  await page.goBack();
}

// Toasts are portaled outside <main>, so these tell a toast from the same text
// on a history entry. A toast's text appears twice, first in a hidden
// screen-reader announcer and then in the visible toast: take the last.
const toasts = (page: Page) =>
  page.getByRole("region", { name: /Notifications/ });
const inPage = (page: Page) => page.getByRole("main");

const modelPicker = (page: Page) =>
  page.getByRole("combobox", { name: "Model" });

test.describe("image generation", () => {
  test("shows example prompts and a ready model on a direct visit", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockModels(page);
    await page.goto("/image-generation");

    await expect(
      page.getByRole("heading", { name: "Create an image" })
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: /majestic castle/ })
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: /Swiss Alps/ })
    ).toBeVisible();
    await expect(modelPicker(page)).toContainText("Stable Diffusion 3.5");
    await expect(
      page.getByRole("button", { name: "Generate image" })
    ).toBeDisabled();

    expect(errors).toEqual([]);
  });

  test("the model picker lists only healthy image models", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page);
    await page.goto("/image-generation");

    await expect(modelPicker(page)).toContainText("Stable Diffusion 3.5");
    await modelPicker(page).click();
    await expect(
      page.getByRole("option", { name: "Stable Diffusion 3.5" })
    ).toBeVisible();
    // still warming up, and a model of another type
    await expect(
      page.getByRole("option", { name: "SDXL (warming up)" })
    ).toHaveCount(0);
    await expect(page.getByRole("option", { name: "Wan2.2 T2V" })).toHaveCount(
      0
    );
    await expect(
      page.getByRole("option", { name: "Llama 3.1 8B" })
    ).toHaveCount(0);
  });

  test("Generate stays disabled until a deployed model has been selected", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page, DEPLOYED, 1500);
    await page.goto("/image-generation");

    await page
      .getByRole("textbox", { name: "Image prompt" })
      .fill("a lighthouse in a storm");
    // the model list is still loading: nothing can be generated yet
    await expect(
      page.getByRole("button", { name: "Waiting for a model" })
    ).toBeDisabled();

    await expect(modelPicker(page)).toContainText("Stable Diffusion 3.5");
    await expect(
      page.getByRole("button", { name: "Generate image" })
    ).toBeEnabled();
  });

  test("explains that no model is ready when none is deployed", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page, {});
    await page.goto("/image-generation");

    await expect(
      page.getByText("No image generation model is ready.")
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Deploy one" })).toBeVisible();
    await page
      .getByRole("textbox", { name: "Image prompt" })
      .fill("a lighthouse");
    await expect(
      page.getByRole("button", { name: "Waiting for a model" })
    ).toBeDisabled();
  });

  test("a showcase prompt generates an image that can be downloaded", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    let requestBody = "";
    await mockBackend(page);
    await mockModels(page);
    await mockImageEndpoint(page, (body) => (requestBody = body));
    await page.goto("/image-generation");

    await page.getByRole("button", { name: /Swiss Alps/ }).click();
    await expect(
      toasts(page).getByText("Prompt loaded into the input area").last()
    ).toBeVisible();
    const prompt = page.getByRole("textbox", { name: "Image prompt" });
    await expect(prompt).toHaveValue(/Swiss Alps at sunrise/);

    await page.getByRole("button", { name: "Generate image" }).click();

    const image = page.getByRole("img", {
      name: /Generated image for: .*Swiss Alps/,
    });
    await expect(image).toBeVisible();
    await expect(image).toHaveAttribute("src", /^blob:/);
    // the newest result is scrolled into view
    await expect(image).toBeInViewport();
    // the request carries the picked model and the prompt, as before
    expect(requestBody).toContain('name="deploy_id"');
    expect(requestBody).toContain("img-1");
    expect(requestBody).toContain("Swiss Alps at sunrise");
    // the input is cleared and ready for the next prompt
    await expect(prompt).toHaveValue("");
    await expect(prompt).toBeFocused();

    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("link", { name: "Download image" }).click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toMatch(/^generated-image-\d+\.jpg$/);

    expect(errors).toEqual([]);
  });

  test("generated images survive navigating away and back", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page);
    await mockImageEndpoint(page);
    await page.goto("/image-generation");

    await page
      .getByRole("textbox", { name: "Image prompt" })
      .fill("a red fox in the snow");
    await page.getByRole("button", { name: "Generate image" }).click();
    await expect(
      page.getByRole("img", { name: /a red fox in the snow/ })
    ).toBeVisible();

    await leaveAndReturn(page);

    await expect(page.getByText("Generated images")).toBeVisible();
    await expect(
      page.getByText("a red fox in the snow", { exact: true })
    ).toBeVisible();
    await expect(
      page.getByRole("img", { name: /a red fox in the snow/ })
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Create an image" })
    ).toHaveCount(0);

    // and clearing the history brings the example prompts back
    await page.getByRole("button", { name: "Clear all" }).click();
    await expect(
      page.getByRole("heading", { name: "Create an image" })
    ).toBeVisible();
  });

  test("an image still lands when the page was left mid-request", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page);
    await page.route("**/models-api/image-generation/", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      await route.fulfill({ status: 200, contentType: "image/png", body: PNG });
    });
    await page.goto("/image-generation");

    await page
      .getByRole("textbox", { name: "Image prompt" })
      .fill("a paper boat");
    await page.getByRole("button", { name: "Generate image" }).click();
    await expect(page.getByText("Generating your image…")).toBeVisible();

    await leaveAndReturn(page);

    await expect(page.getByRole("img", { name: /a paper boat/ })).toBeVisible();
  });

  test("a failed generation shows an error toast and a failed entry", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page);
    await page.route("**/models-api/image-generation/", (route) =>
      route.fulfill({ status: 500, contentType: "text/plain", body: "boom" })
    );
    await page.goto("/image-generation");

    await page
      .getByRole("textbox", { name: "Image prompt" })
      .fill("a broken thing");
    await page.getByRole("button", { name: "Generate image" }).click();

    // once in the toast, once on the entry in the history
    await expect(
      toasts(page)
        .getByText(/Couldn't generate the image/)
        .last()
    ).toBeVisible();
    await expect(
      inPage(page).getByText(/Couldn't generate the image/)
    ).toBeVisible();
    await expect(page.getByRole("img", { name: /a broken thing/ })).toHaveCount(
      0
    );
    // and the next prompt can be tried straight away
    await expect(
      page.getByRole("button", { name: "Generate image" })
    ).toBeDisabled();
    await page
      .getByRole("textbox", { name: "Image prompt" })
      .fill("something else");
    await expect(
      page.getByRole("button", { name: "Generate image" })
    ).toBeEnabled();
  });
});

const mockVideoEndpoints = async (page: Page, phases: string[]) => {
  const calls = { status: 0, download: 0 };
  await page.route("**/models-api/video-generation/", (route) =>
    route.fulfill(json({ job_id: "job-1" }))
  );
  await page.route("**/models-api/video-generation/status/**", (route) => {
    const phase = phases[Math.min(calls.status++, phases.length - 1)];
    return route.fulfill(json({ phase }));
  });
  await page.route("**/models-api/video-generation/download/**", (route) => {
    calls.download++;
    return route.fulfill({
      status: 200,
      contentType: "video/webm",
      body: WEBM,
    });
  });
  return calls;
};

test.describe("video generation", () => {
  test("shows example prompts and a ready model on a direct visit", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockModels(page);
    await page.goto("/video-generation");

    await expect(
      page.getByRole("heading", { name: "Create a video" })
    ).toBeVisible();
    await expect(modelPicker(page)).toContainText("Wan2.2 T2V");
    await expect(
      page.getByRole("button", { name: "Generate video" })
    ).toBeDisabled();

    await modelPicker(page).click();
    await expect(
      page.getByRole("option", { name: "Wan2.2 T2V" })
    ).toBeVisible();
    await expect(
      page.getByRole("option", { name: "Stable Diffusion 3.5" })
    ).toHaveCount(0);
    await expect(
      page.getByRole("option", { name: "Llama 3.1 8B" })
    ).toHaveCount(0);

    expect(errors).toEqual([]);
  });

  test("explains that no model is ready when none is deployed", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page, {});
    await page.goto("/video-generation");

    await expect(
      page.getByText("No video generation model is ready.")
    ).toBeVisible();
    await page.getByRole("textbox", { name: "Video prompt" }).fill("a sunrise");
    await expect(
      page.getByRole("button", { name: "Waiting for a model" })
    ).toBeDisabled();
  });

  test("polls the job to completion, then plays and downloads the video", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockModels(page);
    const calls = await mockVideoEndpoints(page, [
      "queued",
      "in_progress",
      "completed",
    ]);
    await page.goto("/video-generation");

    await page
      .getByRole("button", {
        name: /golden retriever running through a field of sunflowers/,
      })
      .click();
    await page.getByRole("button", { name: "Generate video" }).click();

    const progress = page.getByRole("status", {
      name: "Video generation progress",
    });
    await expect(progress).toContainText("Queued…");
    await expect(
      page.getByRole("button", { name: "Generating video" })
    ).toBeDisabled();
    await expect(progress).toContainText("Generating your video…");
    await expect(progress).toContainText(/\d:\d\d/);

    const video = page.getByLabel("Generated video");
    await expect(video).toBeVisible({ timeout: 20_000 });
    await expect(video).toHaveAttribute("src", /^blob:/);
    await expect(progress).toHaveCount(0);
    expect(calls.download).toBe(1);
    // the clip really decodes
    await expect
      .poll(() => video.evaluate((el: HTMLVideoElement) => el.readyState))
      .toBeGreaterThan(0);

    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("link", { name: "Download video" }).click();
    expect((await downloadPromise).suggestedFilename()).toMatch(
      /^generated-video-\d+\.mp4$/
    );

    expect(errors).toEqual([]);
  });

  test("a job keeps running while the page is left, and the video is there on return", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page);
    await mockVideoEndpoints(page, [
      "queued",
      "in_progress",
      "in_progress",
      "completed",
    ]);
    await page.goto("/video-generation");

    await page
      .getByRole("textbox", { name: "Video prompt" })
      .fill("a kite over the sea");
    await page.getByRole("button", { name: "Generate video" }).click();
    await expect(
      page.getByRole("status", { name: "Video generation progress" })
    ).toContainText("Queued…");

    await leaveAndReturn(page);

    // back on the page while the job is still running
    await expect(
      page.getByText("a kite over the sea", { exact: true })
    ).toBeVisible();
    await expect(page.getByLabel("Generated video")).toBeVisible({
      timeout: 25_000,
    });

    await leaveAndReturn(page);
    await expect(page.getByLabel("Generated video")).toBeVisible();
    await page.getByRole("button", { name: "Clear all" }).click();
    await expect(
      page.getByRole("heading", { name: "Create a video" })
    ).toBeVisible();
  });

  test("a failed job shows an error toast and a failed entry", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page);
    await mockVideoEndpoints(page, ["in_progress", "failed"]);
    await page.goto("/video-generation");

    await page
      .getByRole("textbox", { name: "Video prompt" })
      .fill("a doomed clip");
    await page.getByRole("button", { name: "Generate video" }).click();

    const message =
      "Couldn't generate the video: the model reported a failure.";
    await expect(toasts(page).getByText(message).last()).toBeVisible({
      timeout: 15_000,
    });
    await expect(inPage(page).getByText(message)).toBeVisible();
    await expect(page.getByLabel("Generated video")).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Generate video" })
    ).toBeDisabled();
  });

  test("a request the server rejects shows an error toast", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page);
    await page.route("**/models-api/video-generation/", (route) =>
      route.fulfill({ status: 500, contentType: "text/plain", body: "boom" })
    );
    await page.goto("/video-generation");

    await page
      .getByRole("textbox", { name: "Video prompt" })
      .fill("a rejected clip");
    await page.getByRole("button", { name: "Generate video" }).click();

    await expect(
      toasts(page)
        .getByText(/Couldn't generate the video/)
        .last()
    ).toBeVisible();
    await expect(
      inPage(page).getByText(/Couldn't generate the video/)
    ).toBeVisible();
  });
});
