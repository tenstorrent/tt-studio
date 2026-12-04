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
      body: JSON.stringify(buildChipStatus(occupiedSlots, boardType, totalSlots)),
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

test.describe("Whole-board All Devices deployment flow", () => {
  test("omits device_id when deploying FLUX.1-schnell with All Devices on P300x2", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, []);

    let deployPayload: Record<string, unknown> | null = null;
    await page.route("**/docker-api/deploy/", async (route) => {
      deployPayload = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          job_id: "e2e-flux-1",
          allocated_device_id: 0,
        }),
      });
    });

    await page.goto("/?view=single");

    const dropdown = page.locator('[data-tour="model-select-dropdown"]');
    await expect(dropdown).toBeVisible({ timeout: 15000 });
    await dropdown.click();

    await page.getByRole("option", { name: /FLUX\.1-schnell/ }).click();
    await page.getByRole("button", { name: "Next" }).click();

    const hwToggle = page.locator('[data-tour="hardware-config-toggle"]');
    await expect(hwToggle).toBeVisible({ timeout: 10000 });
    await hwToggle.click();

    const allDevicesCard = page.locator('[data-tour="hardware-mode-multi"]');
    await expect(allDevicesCard).toBeVisible({ timeout: 10000 });
    await allDevicesCard.click();

    const deployBtn = page.locator('[data-tour="deploy-button"]');
    await expect(deployBtn).toBeEnabled({ timeout: 10000 });
    await expect(deployBtn).toContainText("Deploy Model");
    await deployBtn.click();

    await expect
      .poll(() => deployPayload, { timeout: 10000 })
      .not.toBeNull();
    expect(deployPayload).toMatchObject({
      model_id: "id_tt-metal-FLUX.1-schnell-v0.18.0",
    });
    expect(deployPayload).not.toHaveProperty("device_id");
    expect(errors).toEqual([]);
  });

  test("marks whole-board FLUX.1-schnell unavailable when slot 2 is occupied", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, [2]);

    let deployCalled = false;
    await page.route("**/docker-api/deploy/", async (route) => {
      deployCalled = true;
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          job_id: "e2e-flux-blocked",
          allocated_device_id: 0,
        }),
      });
    });

    await page.goto("/?view=single");

    const dropdown = page.locator('[data-tour="model-select-dropdown"]');
    await expect(dropdown).toBeVisible({ timeout: 15000 });
    await dropdown.click();

    const fluxOption = page.getByRole("option", { name: /FLUX\.1-schnell/ });
    await expect(fluxOption).toBeVisible({ timeout: 10000 });
    await expect(fluxOption).toHaveAttribute("aria-disabled", "true");
    await expect(fluxOption).toContainText(
      /Needs all 4 devices — in use by Llama-3\.1-8B-Instruct/
    );
    expect(deployCalled).toBe(false);
    expect(errors).toEqual([]);
  });

  test("enables All Devices and omits device_id for FLUX.1-schnell on T3K", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, [], {
      boardType: "T3K",
      totalSlots: 4,
    });

    let deployPayload: Record<string, unknown> | null = null;
    await page.route("**/docker-api/deploy/", async (route) => {
      deployPayload = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          job_id: "e2e-flux-t3k",
          allocated_device_id: 0,
        }),
      });
    });

    await page.goto("/?view=single");
    await page.locator('[data-tour="model-select-dropdown"]').click();
    await page.getByRole("option", { name: /FLUX\.1-schnell/ }).click();
    await page.getByRole("button", { name: "Next" }).click();
    await page.locator('[data-tour="hardware-config-toggle"]').click();

    await expect(page.locator('[data-tour="hardware-mode-single"]')).toBeDisabled();
    const allDevicesCard = page.locator('[data-tour="hardware-mode-multi"]');
    await expect(allDevicesCard).toBeEnabled();
    await allDevicesCard.click();

    await page.locator('[data-tour="deploy-button"]').click();
    await expect.poll(() => deployPayload, { timeout: 10000 }).not.toBeNull();
    expect(deployPayload).not.toHaveProperty("device_id");
    expect(errors).toEqual([]);
  });

  test("shows all 8 slots and omits device_id on P150X8", async ({ page }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, [], {
      boardType: "P150X8",
      totalSlots: 8,
    });

    let deployPayload: Record<string, unknown> | null = null;
    await page.route("**/docker-api/deploy/", async (route) => {
      deployPayload = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          job_id: "e2e-flux-p150x8",
          allocated_device_id: 0,
        }),
      });
    });

    await page.goto("/?view=single");
    await page.locator('[data-tour="model-select-dropdown"]').click();
    await page.getByRole("option", { name: /FLUX\.1-schnell/ }).click();
    await page.getByRole("button", { name: "Next" }).click();
    await page.locator('[data-tour="hardware-config-toggle"]').click();

    const allDevicesCard = page.locator('[data-tour="hardware-mode-multi"]');
    await expect(allDevicesCard).toContainText("8 × devices");
    await expect(
      page.locator('[data-tour="deploy-summary-info"]')
    ).toContainText("0, 1, 2, 3, 4, 5, 6, 7");

    await page.locator('[data-tour="deploy-button"]').click();
    await expect.poll(() => deployPayload, { timeout: 10000 }).not.toBeNull();
    expect(deployPayload).not.toHaveProperty("device_id");
    expect(errors).toEqual([]);
  });

  test("treats Qwen2.5-7B-Instruct on N150X4 as whole-board All Devices", async ({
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

    let deployPayload: Record<string, unknown> | null = null;
    await page.route("**/docker-api/deploy/", async (route) => {
      deployPayload = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          job_id: "e2e-qwen25-n150x4",
          allocated_device_id: 0,
        }),
      });
    });

    await page.goto("/?view=single");
    await page.locator('[data-tour="model-select-dropdown"]').click();
    await page.getByRole("option", { name: /Qwen2\.5-7B-Instruct/ }).click();
    await page.getByRole("button", { name: "Next" }).click();
    await page.locator('[data-tour="hardware-config-toggle"]').click();

    await expect(page.locator('[data-tour="hardware-mode-single"]')).toBeDisabled();
    await expect(page.locator('[data-tour="hardware-mode-multi"]')).toBeEnabled();

    await page.locator('[data-tour="deploy-button"]').click();
    await expect.poll(() => deployPayload, { timeout: 10000 }).not.toBeNull();
    expect(deployPayload).not.toHaveProperty("device_id");
    expect(errors).toEqual([]);
  });
});
