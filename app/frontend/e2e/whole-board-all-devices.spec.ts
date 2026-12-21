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

/** Records the body of the deploy request, answering it like the backend does. */
async function captureDeploy(page: Page, jobId: string) {
  const deploy: { payload: Record<string, unknown> | null } = { payload: null };
  await page.route("**/docker-api/deploy/", async (route) => {
    deploy.payload = route.request().postDataJSON() as Record<string, unknown>;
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
  return deploy;
}

/**
 * A model's card in the catalog: the button named after the model, not any
 * labelled control laid over it (such as a favorite star).
 */
function catalogCard(page: Page, name: RegExp) {
  return page
    .getByRole("button", { name })
    .and(page.locator("button:not([aria-label])"));
}

/** Opens a model's deploy panel from the catalog on the Deployments page. */
async function openDeployPanel(page: Page, name: RegExp) {
  await page.goto("/models-deployed");
  const card = catalogCard(page, name);
  await expect(card).toBeVisible();
  await expect(card).not.toHaveAttribute("aria-disabled", "true");
  await card.click();
  await expect(page.getByRole("heading", { name })).toBeVisible();
}

/** The device chips in the deploy panel (`D.01` …). */
function deviceChips(page: Page) {
  return page.getByRole("button", { name: /^D\.\d+$/ });
}

async function expectWholeBoardSelected(page: Page, devices: number) {
  await expect(page.getByText(`Devices required: ${devices}`)).toBeVisible();
  const chips = deviceChips(page);
  await expect(chips).toHaveCount(devices);
  for (let i = 0; i < devices; i++) {
    // the whole board is booked, so no single device can be picked instead
    await expect(chips.nth(i)).toHaveAttribute("aria-pressed", "true");
    await expect(chips.nth(i)).toBeDisabled();
  }
}

async function deployAndExpectNoDeviceId(
  page: Page,
  deploy: { payload: Record<string, unknown> | null },
  modelId: string
) {
  const button = page.getByRole("button", { name: "Deploy model" });
  await expect(button).toBeEnabled();
  await button.click();
  await expect.poll(() => deploy.payload).not.toBeNull();
  expect(deploy.payload).toMatchObject({ model_id: modelId });
  // the backend books every slot of a whole-board deploy itself
  expect(deploy.payload).not.toHaveProperty("device_id");
}

test.describe("Whole-board All Devices deployment flow", () => {
  test("omits device_id when deploying FLUX.1-schnell with All Devices on P300x2", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, []);
    const deploy = await captureDeploy(page, "e2e-flux-1");

    await openDeployPanel(page, /FLUX\.1-schnell/);
    await expectWholeBoardSelected(page, 4);
    await deployAndExpectNoDeviceId(
      page,
      deploy,
      "id_tt-metal-FLUX.1-schnell-v0.18.0"
    );
    expect(errors).toEqual([]);
  });

  test("marks whole-board FLUX.1-schnell unavailable when slot 2 is occupied", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, [2]);
    const deploy = await captureDeploy(page, "e2e-flux-blocked");

    await page.goto("/models-deployed");
    const card = catalogCard(page, /FLUX\.1-schnell/);
    await expect(card).toBeVisible();
    await expect(card).toHaveAttribute("aria-disabled", "true");
    await card.hover();
    await expect(page.getByRole("tooltip")).toContainText(
      /Needs all 4 devices — in use by Llama-3\.1-8B-Instruct/
    );

    // a disabled card doesn't open the deploy panel
    await card.click({ force: true });
    await expect(
      page.getByRole("button", { name: "Deploy model" })
    ).toHaveCount(0);
    expect(deploy.payload).toBeNull();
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
    const deploy = await captureDeploy(page, "e2e-flux-t3k");

    await openDeployPanel(page, /FLUX\.1-schnell/);
    // the whole board is the only configuration on offer: no single device
    await expect(
      page.getByRole("combobox", { name: "Device configuration" })
    ).toHaveCount(0);
    await expectWholeBoardSelected(page, 4);
    await deployAndExpectNoDeviceId(
      page,
      deploy,
      "id_tt-metal-FLUX.1-schnell-v0.18.0"
    );
    expect(errors).toEqual([]);
  });

  test("shows all 8 slots and omits device_id on P150X8", async ({ page }) => {
    const errors = collectPageErrors(page);
    await setupWholeBoardMocks(page, [], {
      boardType: "P150X8",
      totalSlots: 8,
    });
    const deploy = await captureDeploy(page, "e2e-flux-p150x8");

    await openDeployPanel(page, /FLUX\.1-schnell/);
    await expectWholeBoardSelected(page, 8);
    await deployAndExpectNoDeviceId(
      page,
      deploy,
      "id_tt-metal-FLUX.1-schnell-v0.18.0"
    );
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
    const deploy = await captureDeploy(page, "e2e-qwen25-n150x4");

    await openDeployPanel(page, /Qwen2\.5-7B-Instruct/);
    await expectWholeBoardSelected(page, 4);
    await deployAndExpectNoDeviceId(
      page,
      deploy,
      "id_tt-metal-Qwen2.5-7B-Instruct-v0.19.0"
    );
    expect(errors).toEqual([]);
  });
});
