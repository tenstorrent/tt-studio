// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { deflateSync } from "node:zlib";
import { test, expect, type Page, type Route } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

// Object detection, face recognition and embedding pages, against mocked
// model-list and inference endpoints (there is no backend behind `vite
// preview`). Real inference is not exercised here.

const json = (body: unknown, status = 200) => ({
  status,
  contentType: "application/json",
  body: JSON.stringify(body),
});

interface MockModel {
  id: string;
  name: string;
  hf: string;
  type: string;
}

const DETECTOR: MockModel = {
  id: "det-1",
  name: "YOLOv4",
  hf: "tt/yolov4",
  type: "cnn",
};
const FACE_MODEL: MockModel = {
  id: "face-1",
  name: "InsightFace",
  hf: "tt/insightface",
  type: "face_recognition",
};
const EMBEDDER: MockModel = {
  id: "emb-1",
  name: "BGE Large",
  hf: "BAAI/bge-large-en-v1.5",
  type: "embedding",
};

/** A toast's visible text (the same text is also read out by a hidden live region). */
const toast = (page: Page, text: string | RegExp) =>
  page.locator(".vesper-toast-children", { hasText: text });

/** What `/models-api/deployed/` lists, and which of them report healthy. */
async function mockModels(page: Page, models: MockModel[]) {
  await page.route("**/models-api/deployed/", (route) =>
    route.fulfill(
      json(
        Object.fromEntries(
          models.map((m) => [
            m.id,
            {
              model_impl: {
                model_name: m.name,
                hf_model_id: m.hf,
                model_type: m.type,
              },
            },
          ])
        )
      )
    )
  );
  await page.route("**/models-api/health/**", (route) =>
    route.fulfill({ status: 200, body: "" })
  );
}

// --- a small PNG to upload: grey, with a red block where the model "finds" a
// dog (x 25-62.5%, y 20-70%) -----------------------------------------------

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(data: Buffer) {
  let c = 0xffffffff;
  for (const byte of data) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type: string, data: Buffer) {
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([length, body, crc]);
}

function makePng(width: number, height: number) {
  const rows: Buffer[] = [];
  for (let y = 0; y < height; y++) {
    const row = Buffer.alloc(1 + width * 3);
    for (let x = 0; x < width; x++) {
      const inBlock =
        x >= width * 0.25 &&
        x < width * 0.625 &&
        y >= height * 0.2 &&
        y < height * 0.7;
      row.set(inBlock ? [200, 40, 40] : [170, 170, 170], 1 + x * 3);
    }
    rows.push(row);
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8); // 8-bit RGB
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", deflateSync(Buffer.concat(rows))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

const PICTURE = {
  name: "street.png",
  mimeType: "image/png",
  buffer: makePng(400, 300),
};

// [xmin, ymin, xmax, ymax, confidence, class id, name], as fractions
const DETECTIONS = [
  [0.25, 0.2, 0.625, 0.7, 0.912, 16, "dog"],
  [0.05, 0.05, 0.2, 0.3, 0.55, 0, "person"],
  [0.7, 0.6, 0.95, 0.9, 0.31, 15, "cat"],
];

// A fake camera feed stands in for a webcam in headless Chromium, and the
// permission prompt is answered. (launchOptions can only be set per file.)
test.use({
  permissions: ["camera"],
  launchOptions: {
    args: [
      "--use-fake-device-for-media-stream",
      "--use-fake-ui-for-media-stream",
    ],
  },
});

// ---------------------------------------------------------------------------

test.describe("object detection", () => {
  test("picks a model, then detects and draws the objects in an uploaded image", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockModels(page, [DETECTOR]);
    let sent: { deployId: string | null; hasImage: boolean } | null = null;
    await page.route("**/models-api/object-detection/", (route) => {
      const body = route.request().postData() ?? "";
      sent = {
        deployId: /name="deploy_id"\r\n\r\n([^\r]*)/.exec(body)?.[1] ?? null,
        hasImage: body.includes('name="image"'),
      };
      return route.fulfill(json(DETECTIONS));
    });

    await page.goto("/object-detection");
    await expect(
      page.getByRole("heading", { name: "Object Detection" })
    ).toBeVisible();
    // the healthy model is picked and shown in the picker
    await expect(page.getByRole("combobox", { name: "Model" })).toContainText(
      "YOLOv4"
    );

    await page.getByRole("tab", { name: "File upload" }).click();
    await expect(page.getByText("Drag and drop an image")).toBeVisible();
    await expect(
      page.getByText("Detections for the image appear here.")
    ).toBeVisible();

    await page.getByLabel("Upload an image").setInputFiles(PICTURE);

    // results are drawn: a box per detection, with name and confidence
    const boxes = page.getByTestId("detection-box");
    await expect(boxes).toHaveCount(3);
    await expect(boxes.first()).toContainText("dog 91%");
    await expect(boxes.nth(1)).toContainText("person 55%");
    expect(sent).toEqual({ deployId: DETECTOR.id, hasImage: true });

    // colour follows confidence: green above 70%, amber above 50%, red below
    await expect(boxes.nth(0)).toHaveClass(/border-vesper-border-success-base/);
    await expect(boxes.nth(1)).toHaveClass(/border-vesper-border-warning-base/);
    await expect(boxes.nth(2)).toHaveClass(/border-vesper-border-error-base/);

    // the first box sits where the model found the dog, on the picture
    const picture = await page
      .getByRole("img", { name: "Uploaded: street.png" })
      .boundingBox();
    const dog = await boxes.first().boundingBox();
    expect(picture && dog).toBeTruthy();
    expect(
      Math.abs(dog!.x - (picture!.x + picture!.width * 0.25))
    ).toBeLessThan(2.5);
    expect(
      Math.abs(dog!.y - (picture!.y + picture!.height * 0.2))
    ).toBeLessThan(2.5);
    expect(Math.abs(dog!.width - picture!.width * 0.375)).toBeLessThan(2.5);
    expect(Math.abs(dog!.height - picture!.height * 0.5)).toBeLessThan(2.5);

    // the results panel lists the same detections
    const results = page.getByRole("region", { name: "Detection results" });
    await expect(results.getByText("400 × 300")).toBeVisible();
    await expect(results.getByTestId("detection-row")).toHaveCount(3);
    await expect(results.getByTestId("detection-row").first()).toContainText(
      "91.2%"
    );

    // hovering a row highlights its box, and expanding shows the coordinates
    await results.getByTestId("detection-row").nth(1).hover();
    await expect(boxes.nth(1)).toHaveClass(/border-vesper-border-accent-base/);
    await results.getByRole("button", { name: "Show details for dog" }).click();
    await expect(results.getByText("x-min 0.250")).toBeVisible();
    await expect(results.getByText("ID 16")).toBeVisible();

    // removing the picture clears the boxes and the list
    await page.getByRole("button", { name: "Remove image" }).click();
    await expect(boxes).toHaveCount(0);
    await expect(page.getByText("Drag and drop an image")).toBeVisible();
    await expect(results.getByTestId("detection-row")).toHaveCount(0);

    expect(errors).toEqual([]);
  });

  test("says so when the picture has no objects in it", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [DETECTOR]);
    await page.route("**/models-api/object-detection/", (route) =>
      route.fulfill(json([]))
    );

    await page.goto("/object-detection");
    await page.getByRole("tab", { name: "File upload" }).click();
    await page.getByLabel("Upload an image").setInputFiles(PICTURE);

    await expect(page.getByText("No objects were detected.")).toBeVisible();
    await expect(page.getByTestId("detection-box")).toHaveCount(0);
  });

  test("shows the reason a detection failed and can try again", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page, [DETECTOR]);
    let failing = true;
    await page.route("**/models-api/object-detection/", (route) =>
      failing
        ? route.fulfill(json({ error: "The model is still warming up" }, 503))
        : route.fulfill(json(DETECTIONS))
    );

    await page.goto("/object-detection");
    await page.getByRole("tab", { name: "File upload" }).click();
    await page.getByLabel("Upload an image").setInputFiles(PICTURE);

    await expect(
      page.getByText("Couldn't detect objects: The model is still warming up")
    ).toBeVisible();
    await expect(page.getByTestId("detection-box")).toHaveCount(0);

    failing = false;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByTestId("detection-box")).toHaveCount(3);
    await expect(page.getByText(/Couldn't detect objects/)).toHaveCount(0);
  });

  test("explains that no model is ready, and where to deploy one", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page, []);

    await page.goto("/object-detection");

    await expect(
      page.getByText("No object detection model is ready.")
    ).toBeVisible();
    await expect(
      page.getByRole("link", { name: "Deploy one" })
    ).toHaveAttribute("href", "/models-deployed");
    await expect(
      page.getByText("Live detections appear here once the webcam is on.")
    ).toBeVisible();
  });

  test.describe("webcam", () => {
    test("streams frames to the model and draws live boxes until stopped", async ({
      page,
    }) => {
      const errors = collectPageErrors(page);
      await mockBackend(page);
      await mockModels(page, [DETECTOR]);
      let frames = 0;
      await page.route("**/models-api/object-detection/", (route) => {
        frames += 1;
        return route.fulfill(json(DETECTIONS.slice(0, 1)));
      });

      await page.goto("/object-detection");
      // the webcam is the first source on offer
      await expect(page.getByText("Start webcam")).toBeVisible();
      await page.getByRole("button", { name: /Start webcam/ }).click();

      await expect(page.getByText("Live", { exact: true })).toBeVisible();
      const box = page.getByTestId("detection-box");
      await expect(box).toHaveCount(1);
      await expect(box).toContainText("dog 91%");
      expect(frames).toBeGreaterThan(0);

      // the box follows the video: same corner, same share of its size
      const video = await page.getByLabel("Webcam preview").boundingBox();
      const drawn = await box.boundingBox();
      expect(
        Math.abs(drawn!.x - (video!.x + video!.width * 0.25))
      ).toBeLessThan(2.5);
      expect(Math.abs(drawn!.height - video!.height * 0.5)).toBeLessThan(2.5);

      await page.getByRole("button", { name: "Stop capture" }).click();
      await expect(page.getByTestId("detection-box")).toHaveCount(0);
      await expect(page.getByText("Start webcam")).toBeVisible();
      expect(errors).toEqual([]);
    });

    test("tells the user when the camera is blocked", async ({ page }) => {
      await mockBackend(page);
      await mockModels(page, [DETECTOR]);
      await page.addInitScript(() => {
        navigator.mediaDevices.getUserMedia = () =>
          Promise.reject(new DOMException("denied", "NotAllowedError"));
      });

      await page.goto("/object-detection");
      await page.getByRole("button", { name: /Start webcam/ }).click();

      await expect(page.getByText(/Camera access was blocked/)).toBeVisible();
      // back to the start tile, ready for another try
      await expect(
        page.getByRole("button", { name: /Start webcam/ })
      ).toBeVisible();
    });
  });
});

// ---------------------------------------------------------------------------

test.describe("face recognition", () => {
  /** Face endpoints; `recognize` decides what the model "sees" each frame. */
  async function mockFaceApi(
    page: Page,
    recognize: (route: Route) => Promise<void>,
    enrolled: string[] = ["Ada", "Grace"]
  ) {
    const state = {
      enrolled,
      registered: [] as string[],
      deleted: [] as string[],
    };
    await page.route("**/models-api/face-recognition/faces/**", (route) => {
      const request = route.request();
      if (request.method() === "DELETE") {
        const name = decodeURIComponent(
          new URL(request.url()).pathname.split("/").filter(Boolean).pop()!
        );
        state.deleted.push(name);
        state.enrolled = state.enrolled.filter((n) => n !== name);
        return route.fulfill(json({ ok: true }));
      }
      return route.fulfill(json({ faces: state.enrolled }));
    });
    await page.route("**/models-api/face-recognition/recognize/", recognize);
    await page.route("**/models-api/face-recognition/register/", (route) => {
      const body = route.request().postData() ?? "";
      const name = /name="name"\r\n\r\n([^\r]*)/.exec(body)?.[1] ?? "";
      state.registered.push(name);
      state.enrolled = [...state.enrolled, name];
      return route.fulfill(json({ ok: true }));
    });
    return state;
  }

  const unknownFace = (route: Route) =>
    route.fulfill(
      json({
        faces: [
          { box: [160, 120, 400, 400], identity: "Unknown", similarity: 0.31 },
        ],
        inference_ms: 40,
      })
    );

  test("scans the camera, boxes the face and lists who is enrolled", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockModels(page, [FACE_MODEL]);
    await mockFaceApi(page, unknownFace);

    await page.goto("/face-recognition");
    await expect(page.getByRole("combobox", { name: "Model" })).toContainText(
      "InsightFace"
    );
    // the camera starts by itself and scanning begins
    await expect(page.getByText("Scanning")).toBeVisible();

    const face = page.getByTestId("face-box");
    await expect(face).toHaveCount(1);
    await expect(face).toContainText("Unidentified · 31.0%");
    await expect(page.getByText("1 face detected")).toBeVisible();
    await expect(page.getByText("No match", { exact: true })).toBeVisible();

    // 160-400 of 640 px, 120-400 of 480 px: the box covers 37.5% x 58.3%
    const video = await page.getByLabel("Camera preview").boundingBox();
    const drawn = await face.boundingBox();
    expect(Math.abs(drawn!.x - (video!.x + video!.width * 0.25))).toBeLessThan(
      3
    );
    expect(Math.abs(drawn!.width - video!.width * 0.375)).toBeLessThan(3);

    // who is enrolled
    await expect(page.getByText("2 enrolled")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Delete Ada" })
    ).toBeVisible();

    await page.getByRole("button", { name: "Stop camera" }).click();
    await expect(page.getByText("The camera is off")).toBeVisible();
    await expect(page.getByTestId("face-box")).toHaveCount(0);
    expect(errors).toEqual([]);
  });

  test("confirms a known face and offers to continue to the voice agent", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page, [FACE_MODEL]);
    await mockFaceApi(page, (route) =>
      route.fulfill(
        json({
          faces: [
            { box: [160, 120, 400, 400], identity: "Ada", similarity: 0.93 },
          ],
          inference_ms: 40,
        })
      )
    );

    await page.goto("/face-recognition");

    const dialog = page.getByRole("dialog", { name: "Identity confirmed" });
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText("Ada");
    await expect(dialog).toContainText("Match confidence 93.0%");
    await expect(dialog).toContainText("Opening the Voice Agent in");

    // dismissing it keeps the page; scanning carries on
    await dialog.getByRole("button", { name: "Dismiss" }).click();
    await expect(page).toHaveURL(/\/face-recognition$/);

    // and the next confirmation can be followed straight away
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: /Proceed/ }).click();
    await expect(page).toHaveURL(/\/voice-agent$/);
  });

  test("enrolls a face from the camera and deletes one", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [FACE_MODEL]);
    const state = await mockFaceApi(page, unknownFace);

    await page.goto("/face-recognition");
    await expect(page.getByText("Scanning")).toBeVisible();

    // a name is needed first
    const capture = page.getByRole("button", { name: "Capture from camera" });
    await expect(capture).toBeDisabled();
    await page.getByRole("textbox", { name: "Name" }).fill("Katherine");
    await capture.click();

    await expect(toast(page, "Registered: Katherine")).toBeVisible();
    expect(state.registered).toEqual(["Katherine"]);
    await expect(page.getByText("3 enrolled")).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Name" })).toHaveValue("");

    await page.getByRole("button", { name: "Delete Grace" }).click();
    await expect(toast(page, "Deleted: Grace")).toBeVisible();
    expect(state.deleted).toEqual(["Grace"]);
    await expect(page.getByText("2 enrolled")).toBeVisible();
  });

  test("enrolls a face from a photo", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [FACE_MODEL]);
    const state = await mockFaceApi(page, unknownFace);

    await page.goto("/face-recognition");
    await page.getByLabel("Choose a photo to enroll").setInputFiles(PICTURE);
    await expect(page.getByText("street.png")).toBeVisible();

    const enroll = page.getByRole("button", { name: "Enroll", exact: true });
    await expect(enroll).toBeDisabled();
    await page.getByRole("textbox", { name: "Name" }).fill("Margaret");
    await enroll.click();

    await expect(toast(page, "Registered: Margaret")).toBeVisible();
    expect(state.registered).toEqual(["Margaret"]);
    // the photo is cleared once enrolled
    await expect(page.getByText("street.png")).toHaveCount(0);
  });

  test("shows the reason recognition failed", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [FACE_MODEL]);
    await mockFaceApi(page, (route) =>
      route.fulfill(json({ error: "No GPU available" }, 500))
    );

    await page.goto("/face-recognition");

    await expect(
      page.getByText("Recognition request failed: No GPU available")
    ).toBeVisible();
  });

  test("tells the user when enrolling fails", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [FACE_MODEL]);
    await mockFaceApi(page, unknownFace);
    await page.route("**/models-api/face-recognition/register/", (route) =>
      route.fulfill(json({ error: "No face found in the image" }, 400))
    );

    await page.goto("/face-recognition");
    await page.getByLabel("Choose a photo to enroll").setInputFiles(PICTURE);
    await page.getByRole("textbox", { name: "Name" }).fill("Nobody");
    await page.getByRole("button", { name: "Enroll", exact: true }).click();

    await expect(toast(page, "No face found in the image")).toBeVisible();
  });

  test("explains that no model is ready", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, []);

    await page.goto("/face-recognition");

    await expect(
      page.getByText("No face recognition model is ready", { exact: true })
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Deploy one" })).toBeVisible();
    await expect(page.getByLabel("Camera preview")).toHaveCount(0);
  });

  test("tells the user when the camera is blocked", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [FACE_MODEL]);
    await mockFaceApi(page, unknownFace);
    await page.addInitScript(() => {
      navigator.mediaDevices.getUserMedia = () =>
        Promise.reject(new DOMException("denied", "NotAllowedError"));
    });

    await page.goto("/face-recognition");

    await expect(
      toast(page, /Failed to access camera: Camera access was blocked/)
    ).toBeVisible();
    await expect(page.getByText("The camera is off")).toBeVisible();
  });
});

// ---------------------------------------------------------------------------

test.describe("embedding", () => {
  const IDENTITY = `tt-embed:${EMBEDDER.hf}`;

  async function mockCollections(
    page: Page,
    options: { collections?: string[]; queryFails?: boolean } = {}
  ) {
    const state = {
      collections: options.collections ?? ["handbook"],
      created: [] as string[],
      uploaded: [] as string[],
      deleted: [] as string[],
      queries: [] as string[],
    };
    const listed = () =>
      state.collections.map((name) => ({
        id: name,
        name,
        metadata: { embedding_func_name: IDENTITY },
      }));
    await page.route("**/collections-api/", (route) => {
      const request = route.request();
      if (request.method() === "POST") {
        const name = request.postDataJSON().name as string;
        state.created.push(name);
        state.collections.push(name);
        return route.fulfill(json({ name }, 201));
      }
      return route.fulfill(json(listed()));
    });
    await page.route("**/collections-api/*/documents", (route) =>
      route.fulfill(
        json({
          documents: [
            { filename: "handbook.pdf", chunks_count: 12 },
            { filename: "faq.md", chunks_count: 1 },
          ],
          total_files: 2,
        })
      )
    );
    await page.route("**/collections-api/*/insert_document", (route) => {
      state.uploaded.push(new URL(route.request().url()).pathname);
      return route.fulfill(json({ ok: true }));
    });
    await page.route("**/collections-api/*/query**", (route) => {
      state.queries.push(
        new URL(route.request().url()).searchParams.get("query_text") ?? ""
      );
      if (options.queryFails)
        return route.fulfill(json({ error: "Vector store is down" }, 500));
      return route.fulfill(
        json({
          ids: [["c1", "c2"]],
          documents: [
            [
              "Employees accrue twenty days of paid leave each year.",
              "Unused leave carries over for one quarter.",
            ],
          ],
          metadatas: [[{ source: "handbook.pdf" }, { source: "faq.md" }]],
          distances: [[0.1234, 0.5678]],
        })
      );
    });
    await page.route("**/collections-api/*", (route) => {
      const request = route.request();
      if (request.method() !== "DELETE") return route.fallback();
      const name = new URL(request.url()).pathname.split("/").pop()!;
      state.deleted.push(name);
      state.collections = state.collections.filter((c) => c !== name);
      return route.fulfill(json({ ok: true }));
    });
    return state;
  }

  test("searches a collection and ranks chunks by distance", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockModels(page, [EMBEDDER]);
    const state = await mockCollections(page);

    await page.goto("/embedding");
    await expect(
      page.getByRole("heading", { name: "Embeddings" })
    ).toBeVisible();
    await expect(
      page.getByRole("combobox", { name: "Embedding model" })
    ).toContainText("BGE Large");

    // only this model's collections are offered; pick one
    await page.getByRole("combobox", { name: "Collection" }).click();
    await page.getByRole("option", { name: "handbook" }).click();
    await expect(page.getByText('Documents in "handbook"')).toBeVisible();
    await expect(page.getByText("handbook.pdf")).toBeVisible();
    await expect(page.getByText("12 chunks")).toBeVisible();
    await expect(page.getByText("1 chunk", { exact: true })).toBeVisible();

    // search is off until there is a question
    const search = page.getByRole("button", { name: "Search" });
    await expect(search).toBeDisabled();
    await page
      .getByRole("textbox", { name: "Search query" })
      .fill("How much paid leave do I get?");
    await search.click();

    const results = page.getByTestId("search-result");
    await expect(results).toHaveCount(2);
    expect(state.queries).toEqual(["How much paid leave do I get?"]);
    await expect(results.first()).toContainText("handbook.pdf");
    await expect(results.first()).toContainText("distance 0.1234");
    await expect(results.first()).toContainText("twenty days of paid leave");
    await expect(results.nth(1)).toContainText("distance 0.5678");

    // Enter submits as well
    await page.getByRole("textbox", { name: "Search query" }).press("Enter");
    await expect(results).toHaveCount(2);
    expect(state.queries).toHaveLength(2);

    expect(errors).toEqual([]);
  });

  test("embeds an uploaded document into a new collection named after it", async ({
    page,
  }) => {
    await mockBackend(page);
    await mockModels(page, [EMBEDDER]);
    const state = await mockCollections(page, { collections: [] });

    await page.goto("/embedding");
    await expect(
      page.getByText("Drag and drop or click to upload")
    ).toBeVisible();

    await page.getByLabel("Upload documents").setInputFiles({
      name: "Q3 Report (final).md",
      mimeType: "text/markdown",
      buffer: Buffer.from("# Results\nRevenue grew."),
    });

    await expect(page.getByText(/Embedded/)).toBeVisible();
    expect(state.created).toEqual(["q3_report_final"]);
    expect(state.uploaded).toEqual([
      "/collections-api/q3_report_final/insert_document",
    ]);
    // the new collection is selected, so it can be searched straight away
    await expect(
      page.getByRole("combobox", { name: "Collection" })
    ).toContainText("q3_report_final");
    await expect(
      page.getByRole("textbox", { name: "Search query" })
    ).toBeVisible();
  });

  test("flags an upload the backend rejects", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [EMBEDDER]);
    await mockCollections(page, { collections: [] });
    await page.route("**/collections-api/*/insert_document", (route) =>
      route.fulfill(json({ error: "Unsupported file type" }, 400))
    );

    await page.goto("/embedding");
    await page.getByLabel("Upload documents").setInputFiles({
      name: "notes.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("hello"),
    });

    await expect(page.getByText("Unsupported file type")).toBeVisible();
    await expect(page.getByText(/Embedded/)).toHaveCount(0);
  });

  test("shows a failed search as an error", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [EMBEDDER]);
    await mockCollections(page, { queryFails: true });

    await page.goto("/embedding");
    await page.getByRole("combobox", { name: "Collection" }).click();
    await page.getByRole("option", { name: "handbook" }).click();
    await page.getByRole("textbox", { name: "Search query" }).fill("anything");
    await page.getByRole("button", { name: "Search" }).click();

    await expect(
      toast(page, "Search failed: Vector store is down")
    ).toBeVisible();
    await expect(page.getByTestId("search-result")).toHaveCount(0);
  });

  test("asks before deleting a collection", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, [EMBEDDER]);
    const state = await mockCollections(page);

    await page.goto("/embedding");
    await page.getByRole("combobox", { name: "Collection" }).click();
    await page.getByRole("option", { name: "handbook" }).click();

    await page.getByRole("button", { name: "Delete this collection" }).click();
    const dialog = page.getByRole("dialog", { name: "Delete collection?" });
    await dialog.getByRole("button", { name: "Cancel" }).click();
    expect(state.deleted).toEqual([]);

    await page.getByRole("button", { name: "Delete this collection" }).click();
    await dialog.getByRole("button", { name: "Delete" }).click();
    await expect(toast(page, 'Deleted collection "handbook"')).toBeVisible();
    expect(state.deleted).toEqual(["handbook"]);
    await expect(
      page.getByRole("button", { name: "Delete this collection" })
    ).toHaveCount(0);
  });

  test("explains that no embedding model is ready", async ({ page }) => {
    await mockBackend(page);
    await mockModels(page, []);

    await page.goto("/embedding");

    await expect(page.getByText("No embedding model is ready.")).toBeVisible();
    await expect(page.getByRole("link", { name: "Deploy one" })).toBeVisible();
    // nothing to upload or search without a model
    await expect(page.getByLabel("Upload documents")).toHaveCount(0);
  });
});

// ---------------------------------------------------------------------------

test.describe("themes", () => {
  // These pages used to hard-code a dark look; their panels must follow the
  // Vesper theme instead.
  const luminance = (rgb: string) => {
    const [r, g, b] = (rgb.match(/[\d.]+/g) ?? ["0", "0", "0"])
      .slice(0, 3)
      .map(Number);
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
  };

  for (const theme of ["light", "dark"] as const) {
    test(`panels are ${theme} in the ${theme} theme`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme });
      await mockBackend(page);
      await mockModels(page, [DETECTOR, FACE_MODEL, EMBEDDER]);
      await page.addInitScript((value) => {
        document.documentElement.setAttribute("data-vesper-theme", value);
      }, theme);

      const panelBackground = async (path: string, name: string) => {
        await page.goto(path);
        const panel = page.getByRole("region", { name });
        await expect(panel).toBeVisible();
        return panel.evaluate((el) => getComputedStyle(el).backgroundColor);
      };

      const surfaces = [
        await panelBackground("/object-detection", "Detection results"),
        await panelBackground("/face-recognition", "Register a face"),
      ];
      for (const surface of surfaces) {
        if (theme === "light") expect(luminance(surface)).toBeGreaterThan(0.85);
        else expect(luminance(surface)).toBeLessThan(0.2);
      }

      await page.goto("/embedding");
      const card = page
        .locator("section")
        .filter({ hasText: "Embeddings" })
        .first();
      await expect(card).toBeVisible();
      const cardBackground = await card.evaluate(
        (el) => getComputedStyle(el).backgroundColor
      );
      if (theme === "light")
        expect(luminance(cardBackground)).toBeGreaterThan(0.85);
      else expect(luminance(cardBackground)).toBeLessThan(0.2);
    });
  }
});
