// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

function buildChipStatus(
  occupiedSlots: number[],
  boardType = "P300x2",
  totalSlots = 4
) {
  return {
    board_type: boardType,
    total_slots: totalSlots,
    cards:
      boardType === "P300x2"
        ? [
            [0, 1],
            [2, 3],
          ]
        : Array.from({ length: totalSlots }, (_, i) => [i]),
    slots: Array.from({ length: totalSlots }, (_, slotId) => {
      const isOccupied = occupiedSlots.includes(slotId);
      return {
        slot_id: slotId,
        card_index: boardType === "P300x2" ? Math.floor(slotId / 2) : slotId,
        status: isOccupied ? "occupied" : "available",
        model_name: isOccupied ? "Llama-3.1-8B-Instruct" : null,
        container_id: isOccupied ? "occupied-container-1" : null,
      };
    }),
  };
}

interface MockContainerRow {
  id: string;
  name: string;
  compatible_boards: string[];
  model_type: string;
  display_model_type: string;
  current_board: string;
  chips_required: number;
  deploys_whole_board?: boolean;
  hf_model_id: string;
}

const DEFAULT_FLUX_ROW: MockContainerRow = {
  id: "id_tt-metal-FLUX.1-schnell-v0.18.0",
  name: "FLUX.1-schnell",
  compatible_boards: ["P300x2", "P150X8", "T3K"],
  model_type: "image_generation",
  display_model_type: "IMAGE",
  current_board: "P300x2",
  chips_required: 1,
  deploys_whole_board: true,
  hf_model_id: "black-forest-labs/FLUX.1-schnell",
};

async function setupWholeBoardMocks(
  page: Page,
  occupiedSlots: number[],
  options?: {
    boardType?: string;
    totalSlots?: number;
    containerRow?: Partial<MockContainerRow>;
  }
) {
  const boardType = options?.boardType ?? "P300x2";
  const totalSlots = options?.totalSlots ?? 4;
  const row: MockContainerRow = {
    ...DEFAULT_FLUX_ROW,
    current_board: boardType,
    ...options?.containerRow,
  };
  await page.addInitScript(() => {
    window.localStorage.setItem("tourCompleted:onboarding", "true");
    window.localStorage.setItem("tourCompleted:deploy-model", "true");
  });

  await mockBackend(page);

  // Prevent public/.cleanup-pending from clearing localStorage tour state.
  await page.route("**/.cleanup-pending", (route) =>
    route.fulfill({ status: 404, body: "" })
  );

  await page.route("**/settings-api/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        setup_complete: true,
        jwt_secret: { set: true },
        hf_token: { set: true },
        tavily_api_key: { set: false },
        tts_api_key: { set: false },
        artifact: {},
      }),
    })
  );

  await page.route("**/training-api/**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([]),
    })
  );

  await page.route("**/settings-api/hf-check/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        ok: true,
        results: [
          {
            label: row.name,
            repo: row.hf_model_id,
            status: "granted",
            http_status: 200,
            url: `https://huggingface.co/${row.hf_model_id}`,
          },
        ],
      }),
    })
  );

  await page.route("**/docker-api/chip-status/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(
        buildChipStatus(occupiedSlots, boardType, totalSlots)
      ),
    })
  );

  await page.route("**/docker-api/get_containers/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([
        {
          ...row,
          is_compatible: true,
          status: "COMPLETE",
        },
      ]),
    })
  );
}

// Drives the Vesper deploy wizard (Deployments > catalog card > Deploy model).
async function openWizard(page: Page, modelName: string) {
  await page.goto("/models-deployed");
  await page.getByText(modelName, { exact: true }).first().click();
  await expect(
    page.getByRole("button", { name: "Deploy model" })
  ).toBeVisible();
}

function captureDeploy(page: Page, jobId: string) {
  const seen: { payload: Record<string, unknown> | null } = { payload: null };
  void page.route("**/docker-api/deploy/", async (route) => {
    seen.payload = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        status: "success",
        job_id: jobId,
        allocated_device_id: 0,
      }),
    });
  });
  return seen;
}

test.describe("Whole-board deploy flow", () => {
  test("deploys FLUX.1-schnell on the whole P300x2 board without pinning a chip", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, []);
    const deploy = captureDeploy(page, "e2e-flux-1");

    await openWizard(page, "FLUX.1-schnell");
    await expect(page.getByText("Devices required: 4")).toBeVisible();
    await page.getByRole("button", { name: "Deploy model" }).click();

    await expect.poll(() => deploy.payload, { timeout: 10000 }).not.toBeNull();
    expect(deploy.payload).toMatchObject({ model_id: DEFAULT_FLUX_ROW.id });
    expect(deploy.payload).not.toHaveProperty("device_id");
    expect(errors).toEqual([]);
  });

  test("won't deploy whole-board FLUX.1-schnell while slot 2 is occupied", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, [2]);
    const deploy = captureDeploy(page, "e2e-flux-blocked");

    await page.goto("/models-deployed");
    // The catalog card is disabled: the whole board isn't free.
    await expect(
      page.getByRole("button", { name: /FLUX\.1-schnell/ })
    ).toBeDisabled();
    expect(deploy.payload).toBeNull();
    expect(errors).toEqual([]);
  });

  for (const boardType of ["T3K", "P150X8"]) {
    test(`books all 8 slots and omits device_id for FLUX.1-schnell on ${boardType}`, async ({
      page,
    }) => {
      const errors = collectPageErrors(page);
      await setupWholeBoardMocks(page, [], { boardType, totalSlots: 8 });
      const deploy = captureDeploy(page, `e2e-flux-${boardType}`);

      await openWizard(page, "FLUX.1-schnell");
      await expect(page.getByText("Devices required: 8")).toBeVisible();
      await expect(page.getByRole("button", { name: "D.08" })).toBeVisible();
      await page.getByRole("button", { name: "Deploy model" }).click();

      await expect
        .poll(() => deploy.payload, { timeout: 10000 })
        .not.toBeNull();
      expect(deploy.payload).not.toHaveProperty("device_id");
      expect(errors).toEqual([]);
    });
  }

  test("treats Qwen2.5-7B-Instruct on N150X4 as a whole-board deploy", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, [], {
      boardType: "N150X4",
      totalSlots: 4,
      containerRow: {
        id: "id_tt-metal-Qwen2.5-7B-Instruct-v0.19.0",
        name: "Qwen2.5-7B-Instruct",
        compatible_boards: ["N150X4", "N300"],
        model_type: "chat",
        display_model_type: "LLM",
        current_board: "N150X4",
        chips_required: 1,
        deploys_whole_board: true,
        hf_model_id: "Qwen/Qwen2.5-7B-Instruct",
      },
    });
    const deploy = captureDeploy(page, "e2e-qwen25-n150x4");

    await openWizard(page, "Qwen2.5-7B-Instruct");
    await expect(page.getByText("Devices required: 4")).toBeVisible();
    await page.getByRole("button", { name: "Deploy model" }).click();

    await expect.poll(() => deploy.payload, { timeout: 10000 }).not.toBeNull();
    expect(deploy.payload).not.toHaveProperty("device_id");
    expect(errors).toEqual([]);
  });
});
