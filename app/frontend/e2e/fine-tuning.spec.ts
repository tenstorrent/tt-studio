// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page, type Route } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

// The fine-tuning pages talk to the training container through the backend's
// /training-api/ proxy. `vite preview` has no backend, so everything the pages
// call is answered here, from a small in-memory copy of the container's state.

const NOW = Math.floor(Date.now() / 1000);

const RUNNING = "7f3a9c21-1111-4a55-9a00-aaaaaaaaaaa1";
const COMPLETED = "c90d1f77-3333-4c77-8c00-aaaaaaaaaaa3";
const FAILED = "d41a7e33-4444-4d88-8d00-aaaaaaaaaaa4";

type Job = Record<string, unknown> & { id: string; status: string };

const baseJobs = (): Job[] => [
  {
    id: RUNNING,
    status: "in_progress",
    model: "Llama-3.2-1B-Instruct",
    request_parameters: {
      dataset_loader: "Custom",
      train_dataset_path: "/data/custom_datasets/support_tickets.json",
      learning_rate: 0.00006,
      batch_size: 8,
      lora_task_type: "CAUSAL_LM",
    },
    created_at: NOW - 1800,
    progress: { current_step: 42, total_steps: 100 },
  },
  {
    id: COMPLETED,
    status: "completed",
    model: "Llama-3.2-1B-Instruct",
    request_parameters: { dataset_loader: "alpaca" },
    created_at: NOW - 86400,
    completed_at: NOW - 80000,
    progress: { current_step: 100, total_steps: 100 },
  },
  {
    id: FAILED,
    status: "failed",
    model: "Gemma-2B",
    request_parameters: { dataset_loader: "sst2" },
    created_at: NOW - 172800,
    error: { code: "OOM", message: "out of device memory" },
    progress: { current_step: 7, total_steps: 250 },
  },
];

// Long-form metric rows, the way the container records them.
const baseMetrics = () =>
  [5, 10, 15, 20, 25, 30, 35, 40].flatMap((step) => [
    {
      global_step: step,
      epoch: step / 40,
      metric_name: "train_loss",
      value: 2.4 * Math.exp(-step / 22) + 0.35,
      learning_rate: 6e-5 * (1 - step / 100),
    },
    ...(step % 10 === 0
      ? [
          {
            global_step: step,
            epoch: step / 40,
            metric_name: "val_loss",
            value: 2.5 * Math.exp(-step / 25) + 0.5,
            learning_rate: 6e-5 * (1 - step / 100),
          },
        ]
      : []),
  ]);

const baseLogs = () => [
  { timestamp: NOW - 1700, type: "info", message: "Starting fine-tuning job" },
  { timestamp: NOW - 900, type: "eval", message: "step=10 val_loss=1.0412" },
  { timestamp: NOW - 300, type: "error", message: "Retrying batch 42" },
];

const baseCheckpoints = () => [
  {
    id: "step-10",
    step: 10,
    epoch: 0.25,
    metrics: { train_loss: 1.412, val_loss: 1.0412 },
    created_at: NOW - 690,
    size_bytes: 412_000_000,
  },
  {
    id: "step-40",
    step: 40,
    epoch: 1,
    metrics: { train_loss: 0.7311 },
    created_at: NOW - 120,
    size_bytes: 412_000_000,
  },
];

// The deployed training container's catalog: the model it serves, the
// datasets it knows and the device it runs on.
const CATALOG = {
  models: [
    {
      id: "llama-3.2-1b",
      display_name: "Llama-3.2-1B-Instruct",
      supported: true,
    },
  ],
  datasets: [{ id: "alpaca", name: "Alpaca" }],
  clusters: [{ id: "n150" }],
};

const CUSTOM_DATASETS = [
  {
    id: "support_tickets.json",
    name: "support_tickets.json",
    size_bytes: 1_240_000,
    modified_at: NOW - 7200,
  },
];

const DATASET_CONTENT = JSON.stringify([
  { prompt: "How do I reset my password?", completion: "Open Settings." },
  { prompt: "Where are invoices?", completion: "Under Billing." },
]);

interface Training {
  jobs: Job[];
  /** Every non-GET request the pages made, as `METHOD path` */
  calls: string[];
  /** Bodies of job-creation requests */
  created: Record<string, unknown>[];
}

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });

async function mockTraining(
  page: Page,
  options: { noContainer?: boolean } = {}
): Promise<Training> {
  const state: Training = { jobs: baseJobs(), calls: [], created: [] };
  await page.route("**/training-api/**", async (route) => {
    const request = route.request();
    const method = request.method();
    const path = new URL(request.url()).pathname.replace("/training-api", "");
    if (method !== "GET") state.calls.push(`${method} ${path}`);

    if (options.noContainer) {
      return json(route, { error: "No running fine-tuning container" }, 404);
    }
    if (path === "/catalog/") return json(route, CATALOG);
    if (path === "/datasets/custom/") return json(route, CUSTOM_DATASETS);
    if (path.startsWith("/datasets/custom/")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: DATASET_CONTENT,
      });
    }
    if (path === "/merged-checkpoints/") return json(route, []);
    if (path === "/jobs/" && method === "GET") return json(route, state.jobs);
    if (path === "/jobs/" && method === "POST") {
      state.created.push(request.postDataJSON());
      const job: Job = {
        id: "a1b2c3d4-9999-4aaa-8aaa-aaaaaaaaaaa9",
        status: "queued",
        model: "Llama-3.2-1B-Instruct",
        request_parameters: { dataset_loader: "alpaca" },
        created_at: Math.floor(Date.now() / 1000),
      };
      state.jobs = [job, ...state.jobs];
      return json(route, job, 201);
    }

    const merge = path.match(
      /^\/jobs\/([^/]+)\/checkpoints\/([^/]+)\/merge\/$/
    );
    if (merge && method === "POST") {
      // a merge is a job of its own, which the page polls until it settles
      state.jobs = [
        ...state.jobs,
        {
          id: "merge-1",
          status: "completed",
          model: "Llama-3.2-1B-Instruct",
          created_at: Math.floor(Date.now() / 1000),
        },
      ];
      return json(route, { id: "merge-1", status: "queued" }, 201);
    }
    if (/^\/merged-checkpoints\/[^/]+\/normalize\/$/.test(path)) {
      return json(route, {});
    }

    const match = path.match(
      /^\/jobs\/([^/]+)\/(metrics|logs|checkpoints|cancel)?\/?$/
    );
    if (!match) return json(route, []);
    const [, id, sub] = match;
    const job = state.jobs.find((j) => j.id === id);
    if (!job) return json(route, { error: "Job not found" }, 404);
    if (method === "DELETE") {
      state.jobs = state.jobs.filter((j) => j.id !== id);
      return json(route, {});
    }
    if (sub === "cancel") {
      job.status = "cancelling";
      return json(route, { status: "cancelling" });
    }
    const hasData = id === RUNNING;
    if (sub === "metrics") return json(route, hasData ? baseMetrics() : []);
    if (sub === "logs") return json(route, hasData ? baseLogs() : []);
    if (sub === "checkpoints") {
      return json(route, hasData ? baseCheckpoints() : []);
    }
    return json(route, job);
  });
  return state;
}

/** The app layout is mounted and the page inside it didn't crash. */
async function expectPageInLayout(page: Page) {
  await expect(
    page.getByRole("navigation").getByRole("link", { name: "TT-Studio" })
  ).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(page.getByText("Something went wrong on this page")).toHaveCount(
    0
  );
}

// Toasts also keep a visually hidden copy for screen readers; match the shown one.
const toast = (page: Page, text: string) =>
  page.getByText(text).filter({ visible: true });

const jobRow = (page: Page, id: string) =>
  page.getByRole("row").filter({ hasText: id.slice(0, 8) });

test.describe("fine-tuning jobs", () => {
  test("lists running, completed and failed jobs", async ({ page }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockTraining(page);
    await page.goto("/training");
    await expectPageInLayout(page);

    await expect(page.getByText("Beta", { exact: true })).toBeVisible();
    await expect(jobRow(page, RUNNING)).toContainText("Running");
    await expect(jobRow(page, RUNNING)).toContainText("42 / 100");
    await expect(jobRow(page, RUNNING)).toContainText("support_tickets.json");
    await expect(jobRow(page, COMPLETED)).toContainText("Completed");
    await expect(jobRow(page, COMPLETED)).toContainText("alpaca");
    await expect(jobRow(page, FAILED)).toContainText("Failed");
    await expect(jobRow(page, FAILED)).toContainText("Gemma-2B");

    // only unfinished jobs can be cancelled, only finished ones deleted
    await expect(
      jobRow(page, RUNNING).getByRole("button", { name: "Cancel" })
    ).toBeVisible();
    await expect(
      jobRow(page, COMPLETED).getByRole("button", { name: "Cancel" })
    ).toHaveCount(0);
    await expect(
      jobRow(page, COMPLETED).getByRole("button", { name: /Delete job/ })
    ).toBeVisible();
    await expect(
      jobRow(page, RUNNING).getByRole("button", { name: /Delete job/ })
    ).toHaveCount(0);

    expect(errors).toEqual([]);
  });

  test("says so when no fine-tuning container is running", async ({ page }) => {
    await mockBackend(page);
    await mockTraining(page, { noContainer: true });
    await page.goto("/training");
    await expectPageInLayout(page);

    await expect(
      page.getByText("No fine-tuning container is running")
    ).toBeVisible();
    await expect(
      page.getByRole("link", { name: "Go to Deployments" })
    ).toHaveAttribute("href", "/models-deployed");
  });

  test("cancels a running job from the list", async ({ page }) => {
    await mockBackend(page);
    const training = await mockTraining(page);
    await page.goto("/training");

    await jobRow(page, RUNNING).getByRole("button", { name: "Cancel" }).click();

    await expect(toast(page, "Cancellation requested")).toBeVisible();
    await expect(jobRow(page, RUNNING)).toContainText("Cancelling");
    expect(training.calls).toContain(`POST /jobs/${RUNNING}/cancel/`);
  });

  test("deletes a finished job once confirmed", async ({ page }) => {
    await mockBackend(page);
    const training = await mockTraining(page);
    await page.goto("/training");

    await jobRow(page, COMPLETED)
      .getByRole("button", { name: /Delete job/ })
      .click();
    const dialog = page.getByRole("dialog", {
      name: "Delete fine-tuning job?",
    });
    await expect(dialog).toBeVisible();
    // backing out deletes nothing
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
    expect(training.calls).toEqual([]);

    await jobRow(page, COMPLETED)
      .getByRole("button", { name: /Delete job/ })
      .click();
    await dialog.getByRole("button", { name: "Delete" }).click();

    await expect(jobRow(page, COMPLETED)).toHaveCount(0);
    expect(training.calls).toContain(`DELETE /jobs/${COMPLETED}/`);
    await expect(jobRow(page, FAILED)).toBeVisible();
  });

  test("opens a job from the list", async ({ page }) => {
    await mockBackend(page);
    await mockTraining(page);
    await page.goto("/training");

    await jobRow(page, FAILED).getByText("Gemma-2B").click();

    await expect(page).toHaveURL(new RegExp(`/training/${FAILED}$`));
  });

  test("starts a job on the deployed training model", async ({ page }) => {
    await mockBackend(page);
    const training = await mockTraining(page);
    await page.goto("/training");

    await page.getByRole("button", { name: "New fine-tuning job" }).click();
    const dialog = page.getByRole("dialog", { name: "New Fine-tuning Job" });
    await expect(dialog).toBeVisible();

    // the dataset waits for a model
    await expect(
      dialog.getByRole("combobox", { name: "Dataset" })
    ).toBeDisabled();
    await dialog.getByRole("combobox", { name: "Model" }).click();
    await page.getByRole("option", { name: "Llama-3.2-1B-Instruct" }).click();
    await dialog.getByRole("combobox", { name: "Dataset" }).click();
    await page.getByRole("option", { name: "Alpaca" }).click();

    await dialog.getByRole("spinbutton", { name: "Epochs" }).fill("2");
    await dialog.getByRole("button", { name: "Start Fine-tuning" }).click();

    await expect(dialog).toBeHidden();
    await expect(toast(page, "Fine-tuning job submitted")).toBeVisible();
    expect(training.created).toHaveLength(1);
    expect(training.created[0]).toMatchObject({
      dataset_loader: "alpaca",
      device_type: "n150",
      num_epochs: 2,
      batch_size: 8,
      lora_target_modules: ["q_proj", "v_proj"],
    });
    // the new job shows up without a reload
    await expect(jobRow(page, "a1b2c3d4")).toContainText("Queued");
  });

  test("asks for a model and a dataset before starting", async ({ page }) => {
    await mockBackend(page);
    const training = await mockTraining(page);
    await page.goto("/training");

    await page.getByRole("button", { name: "New fine-tuning job" }).click();
    const dialog = page.getByRole("dialog", { name: "New Fine-tuning Job" });
    await dialog.getByRole("button", { name: "Start Fine-tuning" }).click();

    await expect(
      dialog.getByText("Select a model", { exact: true })
    ).toBeVisible();
    expect(training.created).toEqual([]);
  });

  test("previews an uploaded dataset", async ({ page }) => {
    await mockBackend(page);
    await mockTraining(page);
    await page.goto("/training");

    await page.getByRole("button", { name: /support_tickets\.json/ }).click();

    await expect(page.getByText("Already saved for fine-tuning")).toBeVisible();
    await expect(page.getByText("Showing 2 of 2 rows")).toBeVisible();
    await expect(page.getByText("How do I reset my password?")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Remove dataset" })
    ).toBeVisible();
  });
});

test.describe("fine-tuning job detail", () => {
  test("shows the loss curves, logs and checkpoints of a running job", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockTraining(page);
    await page.goto(`/training/${RUNNING}`);
    await expectPageInLayout(page);

    // summary
    await expect(page.getByText(RUNNING.slice(0, 12))).toBeVisible();
    await expect(page.getByText("Running", { exact: true })).toBeVisible();
    await expect(page.getByText("Step 42 / 100")).toBeVisible();
    await expect(page.getByText("Llama-3.2-1B-Instruct").first()).toBeVisible();
    // staged paths are shown as file names; container-only settings are hidden
    await expect(page.getByText("train dataset:")).toBeVisible();
    await expect(page.getByText("lora_task_type")).toHaveCount(0);

    // metrics: the loss chart (two lines) and the learning rate chart
    const lossChart = page.getByRole("img", {
      name: "Train and validation loss by step",
    });
    await expect(lossChart.locator("path.recharts-line-curve")).toHaveCount(2);
    await expect(
      page
        .getByRole("img", { name: "Learning rate by step" })
        .locator("path.recharts-line-curve")
    ).toHaveCount(1);
    await expect(page.getByText("Train Loss").first()).toBeVisible();
    await expect(page.getByText("Val Loss").first()).toBeVisible();
    // hovering reads off the values at a step
    await lossChart.hover();
    await expect(page.getByText(/^Step \d+$/)).toBeVisible();

    // logs
    await page.getByRole("tab", { name: "Logs" }).click();
    const log = page.getByRole("log", { name: "Fine-tuning job log" });
    await expect(log).toContainText("Starting fine-tuning job");
    await expect(log).toContainText("step=10 val_loss=1.0412");
    await expect(log.getByText("error", { exact: true })).toBeVisible();
    await expect(
      page.getByRole("checkbox", { name: "Auto-scroll" })
    ).toBeChecked();

    // checkpoints
    await page.getByRole("tab", { name: "Checkpoints (2)" }).click();
    const rows = page.getByRole("row").filter({ hasText: "MB" });
    await expect(rows).toHaveCount(2);
    await expect(rows.first()).toContainText("train_loss: 1.4120");
    await expect(rows.first()).toContainText("412 MB");
    await expect(
      rows.first().getByRole("button", { name: "Promote for inference" })
    ).toBeVisible();
    await expect(
      rows.first().getByRole("link", { name: "Download" })
    ).toHaveAttribute(
      "href",
      `/training-api/jobs/${RUNNING}/checkpoints/step-10/`
    );

    expect(errors).toEqual([]);
  });

  test("cancels a running job", async ({ page }) => {
    await mockBackend(page);
    const training = await mockTraining(page);
    await page.goto(`/training/${RUNNING}`);

    await page.getByRole("button", { name: "Cancel Job" }).click();

    await expect(toast(page, "it may take a few minutes")).toBeVisible();
    // the page says so while the container winds the job down
    await expect(
      page.getByText("it won't stop until compilation finishes", {
        exact: false,
      })
    ).toBeVisible();
    await expect(page.getByText("Cancelling", { exact: true })).toBeVisible();
    expect(training.calls).toContain(`POST /jobs/${RUNNING}/cancel/`);
  });

  test("deletes a finished job once confirmed, and returns to the list", async ({
    page,
  }) => {
    await mockBackend(page);
    const training = await mockTraining(page);
    await page.goto(`/training/${COMPLETED}`);

    // the status in the summary heading (the facts below hold a "Completed" time)
    await expect(
      page.getByText("Completed", { exact: true }).first()
    ).toBeVisible();
    // finished jobs can't be cancelled
    await expect(page.getByRole("button", { name: "Cancel Job" })).toHaveCount(
      0
    );
    await expect(page.getByText("No metrics data yet")).toBeVisible();

    await page.getByRole("button", { name: "Delete Job" }).click();
    const dialog = page.getByRole("dialog", {
      name: "Delete fine-tuning job?",
    });
    await expect(dialog).toContainText("permanently deletes the job");
    await dialog.getByRole("button", { name: "Delete" }).click();

    await expect(page).toHaveURL(/\/training$/);
    expect(training.calls).toContain(`DELETE /jobs/${COMPLETED}/`);
    await expect(jobRow(page, FAILED)).toBeVisible();
    await expect(jobRow(page, COMPLETED)).toHaveCount(0);
  });

  test("shows why a job failed", async ({ page }) => {
    await mockBackend(page);
    await mockTraining(page);
    await page.goto(`/training/${FAILED}`);

    await expect(page.getByText("Failed", { exact: true })).toBeVisible();
    await expect(page.getByText("out of device memory")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Delete Job" })
    ).toBeVisible();
  });

  test("promotes a checkpoint for inference", async ({ page }) => {
    await mockBackend(page);
    const training = await mockTraining(page);
    await page.goto(`/training/${RUNNING}`);

    await page.getByRole("tab", { name: "Checkpoints (2)" }).click();
    const first = page
      .getByRole("row")
      .filter({ hasText: "train_loss: 1.4120" });
    await first.getByRole("button", { name: "Promote for inference" }).click();

    await expect(first.getByText("Merging…")).toBeVisible();
    // the merge job is polled until it settles
    await expect(first.getByText("Promoted", { exact: true })).toBeVisible({
      timeout: 20_000,
    });
    await expect(
      first.getByRole("button", { name: "Re-promote" })
    ).toBeVisible();
    expect(training.calls).toContain(
      `POST /jobs/${RUNNING}/checkpoints/step-10/merge/`
    );
    expect(training.calls).toContain(
      "POST /merged-checkpoints/merge-1/normalize/"
    );
  });

  test("says when the job can't be found", async ({ page }) => {
    await mockBackend(page);
    await mockTraining(page);
    await page.goto("/training/does-not-exist");

    await expect(page.getByText("Job not found")).toBeVisible();
    await page.getByRole("button", { name: "Back to Jobs" }).click();
    await expect(page).toHaveURL(/\/training$/);
  });
});
