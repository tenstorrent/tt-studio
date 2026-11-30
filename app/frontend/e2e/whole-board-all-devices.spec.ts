// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

function buildChipStatus(occupiedSlots: number[]) {
  return {
    board_type: "P300x2",
    total_slots: 4,
    cards: [
      [0, 1],
      [2, 3],
    ],
    slots: [0, 1, 2, 3].map((slotId) => {
      const isOccupied = occupiedSlots.includes(slotId);
      return {
        slot_id: slotId,
        card_index: Math.floor(slotId / 2),
        status: isOccupied ? "occupied" : "available",
        model_name: isOccupied ? "Llama-3.1-8B-Instruct" : null,
        container_id: isOccupied ? "occupied-container-1" : null,
      };
    }),
  };
}

async function setupWholeBoardMocks(page: Page, occupiedSlots: number[]) {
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
            label: "FLUX.1-schnell",
            repo: "black-forest-labs/FLUX.1-schnell",
            status: "granted",
            http_status: 200,
            url: "https://huggingface.co/black-forest-labs/FLUX.1-schnell",
          },
        ],
      }),
    })
  );

  await page.route("**/docker-api/chip-status/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(buildChipStatus(occupiedSlots)),
    })
  );

  await page.route("**/docker-api/get_containers/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([
        {
          id: "id_tt-metal-FLUX.1-schnell-v0.18.0",
          name: "FLUX.1-schnell",
          is_compatible: true,
          compatible_boards: ["P300x2"],
          model_type: "image_generation",
          display_model_type: "IMAGE",
          current_board: "P300x2",
          status: "COMPLETE",
          chips_required: 1,
          hf_model_id: "black-forest-labs/FLUX.1-schnell",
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
});
