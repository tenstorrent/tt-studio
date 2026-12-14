// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

const json = (body: unknown, status = 200) => ({
  status,
  contentType: "application/json",
  body: JSON.stringify(body),
});

const CONTAINERS = [
  {
    id: "aaa111",
    name: "vllm-llama",
    image: "ghcr.io/tenstorrent/vllm-llama:0.4.1",
    status: "running",
    port_bindings: {},
    device_ids: [0, 1],
  },
  {
    id: "bbb222",
    name: "mystery-server",
    image: "registry.local/mystery:latest",
    status: "running",
    port_bindings: {},
    device_ids: [2],
  },
];

const CATALOG = {
  status: "success",
  models: {
    llama: {
      model_name: "Llama 3.1 8B Instruct",
      model_type: "CHAT",
      hf_model_id: "meta-llama/Llama-3.1-8B-Instruct",
      service_route: "/v1/chat/completions",
      health_route: "/health",
    },
  },
};

interface RegisterMock {
  /** Bodies of the register requests, in order */
  registered: Record<string, unknown>[];
  /** How many times the containers were listed */
  discoveries: () => number;
}

interface RegisterResponse {
  status?: number;
  body: Record<string, unknown>;
}

// What the register page reads: the containers, what detection finds in them,
// the catalog, and the register endpoint (answered by `respond`; a container it
// registers is no longer listed afterwards).
async function mockRegisterEndpoints(
  page: Page,
  options: {
    containers?: typeof CONTAINERS;
    respond?: (body: Record<string, unknown>) => RegisterResponse;
  } = {}
): Promise<RegisterMock> {
  let discoveries = 0;
  let containers = options.containers ?? CONTAINERS;
  const mock: RegisterMock = { registered: [], discoveries: () => discoveries };
  await mockBackend(page);
  await page.route("**/docker-api/discover-containers/", (route) => {
    discoveries += 1;
    return route.fulfill(json(containers));
  });
  await page.route("**/docker-api/catalog/", (route) =>
    route.fulfill(json(CATALOG))
  );
  await page.route("**/docker-api/detect-model/*/", (route) =>
    route.fulfill(
      json(
        route.request().url().includes("aaa111")
          ? {
              hf_model_id: "meta-llama/Llama-3.1-8B-Instruct",
              model_type: "chat",
              source: "api",
            }
          : {}
      )
    )
  );
  await page.route("**/docker-api/register-external/", (route) => {
    const request = route.request().postDataJSON();
    mock.registered.push(request);
    const { status = 200, body } = options.respond?.(request) ?? {
      body: {
        status: "success",
        container_id: request.container_id,
        container_name:
          request.container_id === "aaa111" ? "vllm-llama" : "mystery-server",
      },
    };
    if (body.status === "success") {
      containers = containers.filter((c) => c.id !== request.container_id);
    }
    return route.fulfill(json(body, status));
  });
  return mock;
}

// The checkbox's input is visually hidden, so it is toggled through its label.
const checkbox = (page: Page, name: string | RegExp) =>
  page.getByRole("checkbox", { name });
const toggle = (page: Page, name: string | RegExp) =>
  checkbox(page, name).locator("xpath=ancestor::label").click();

// a toast's text is also announced to screen readers in a hidden element
const toast = (page: Page, text: string) =>
  page.getByText(text).filter({ visible: true });

const registerButton = (page: Page) =>
  page.getByRole("button", { name: /^Register( \d+)?$/ });

test.describe("register model page", () => {
  test("lists the containers with what detection found in them", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockRegisterEndpoints(page);
    await page.goto("/register-model");

    const llama = page.getByRole("checkbox", { name: /vllm-llama/ });
    await expect(llama).toBeVisible();
    // the model detection named, its type, and the devices it holds
    await expect(page.getByText("Llama 3.1 8B Instruct")).toBeVisible();
    await expect(page.getByText("Chat (LLM)")).toBeVisible();
    await expect(page.getByText("D.01")).toBeVisible();
    await expect(page.getByText("D.02")).toBeVisible();
    // one it couldn't name
    await expect(
      page.getByRole("checkbox", { name: /mystery-server/ })
    ).toBeVisible();
    await expect(page.getByText("Model not identified")).toBeVisible();

    expect(errors).toEqual([]);
  });

  test("keeps Register disabled until a container is selected", async ({
    page,
  }) => {
    await mockRegisterEndpoints(page);
    await page.goto("/register-model");

    const submit = registerButton(page);
    await expect(submit).toBeDisabled();

    await toggle(page, /vllm-llama/);
    await expect(page.getByText("1 of 2 selected")).toBeVisible();
    await expect(submit).toBeEnabled();
    await expect(submit).toHaveText("Register");

    // select all counts both, and deselecting clears them again
    await toggle(page, "Select all");
    await expect(page.getByText("2 of 2 selected")).toBeVisible();
    await expect(submit).toHaveText("Register 2");
    await toggle(page, "Select all");
    await expect(page.getByText("0 of 2 selected")).toBeVisible();
    await expect(submit).toBeDisabled();
  });

  test("asks for the model of a container detection couldn't name", async ({
    page,
  }) => {
    await mockRegisterEndpoints(page);
    await page.goto("/register-model");

    // only a selected container with no identified model shows the fields
    const hfId = page.getByRole("textbox", { name: "Hugging Face model ID" });
    await expect(hfId).toHaveCount(0);
    await toggle(page, /vllm-llama/);
    await expect(hfId).toHaveCount(0);
    await toggle(page, /mystery-server/);
    await expect(hfId).toBeVisible();
    await expect(
      page.getByText(/Left blank, it registers for status/)
    ).toBeVisible();

    // naming a catalog model fills in its type and the fields go away
    await hfId.fill("meta-llama/Llama-3.1-8B-Instruct");
    await hfId.blur();
    await expect(hfId).toHaveCount(0);
    await expect(page.getByText("Chat (LLM)")).toHaveCount(2);
  });

  test("registers the selected containers and returns to deployments", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    const mock = await mockRegisterEndpoints(page);
    await page.goto("/register-model");

    await toggle(page, /vllm-llama/);
    await toggle(page, /mystery-server/);
    const hfId = page.getByRole("textbox", { name: "Hugging Face model ID" });
    await hfId.fill("acme/custom-model");
    await page.getByRole("combobox", { name: "Model type" }).click();
    await page.getByRole("option", { name: "Embedding" }).click();
    await registerButton(page).click();

    await expect(page).toHaveURL(/\/models-deployed$/);
    // one request per container, in the order listed
    expect(mock.registered).toEqual([
      {
        container_id: "aaa111",
        model_type: "chat",
        model_name: "Llama 3.1 8B Instruct",
        hf_model_id: "meta-llama/Llama-3.1-8B-Instruct",
      },
      {
        container_id: "bbb222",
        model_type: "embedding",
        model_name: "",
        hf_model_id: "acme/custom-model",
      },
    ]);
    await expect(toast(page, "Registered vllm-llama")).toBeVisible();
    await expect(toast(page, "Registered mystery-server")).toBeVisible();

    expect(
      errors.filter((error) => error.startsWith("Uncaught page error"))
    ).toEqual([]);
  });

  test("stays on the page and lists what is left when one fails", async ({
    page,
  }) => {
    const mock = await mockRegisterEndpoints(page, {
      respond: (request) =>
        request.container_id === "bbb222"
          ? {
              status: 500,
              body: { status: "error", message: "Port 8000 is not reachable" },
            }
          : {
              body: {
                status: "success",
                container_id: request.container_id,
                container_name: "vllm-llama",
                corrections: ["Health route corrected to /health"],
              },
            },
    });
    await page.goto("/register-model");
    await expect.poll(() => mock.discoveries()).toBe(1);

    await toggle(page, "Select all");
    await registerButton(page).click();

    // the failure is reported against its container, the success carries the
    // backend's corrections, and no redirect happens
    await expect(
      toast(page, "mystery-server: Port 8000 is not reachable")
    ).toBeVisible();
    await expect(
      toast(page, "Registered vllm-llama. Health route corrected to /health")
    ).toBeVisible();
    await expect(page).toHaveURL(/\/register-model$/);

    // the registered container is gone from the list and the other can be retried
    await expect.poll(() => mock.discoveries()).toBe(2);
    await expect(
      page.getByRole("checkbox", { name: /vllm-llama/ })
    ).toHaveCount(0);
    await expect(
      page.getByRole("checkbox", { name: /mystery-server/ })
    ).toBeVisible();
    await expect(registerButton(page)).toBeEnabled();
  });

  test("a request error is reported too, not just a refused registration", async ({
    page,
  }) => {
    await mockRegisterEndpoints(page, {
      containers: [CONTAINERS[0]],
      respond: () => ({
        status: 503,
        body: { message: "Docker control is unavailable" },
      }),
    });
    await page.goto("/register-model");

    await toggle(page, /vllm-llama/);
    await registerButton(page).click();

    await expect(
      toast(page, "vllm-llama: Docker control is unavailable")
    ).toBeVisible();
    await expect(page).toHaveURL(/\/register-model$/);
  });

  test("says so when there is nothing to register", async ({ page }) => {
    await mockRegisterEndpoints(page, { containers: [] });
    await page.goto("/register-model");

    await expect(page.getByText("No Containers Found")).toBeVisible();
    await expect(
      page.getByText(/No unregistered model containers found/)
    ).toBeVisible();
    await expect(page.getByRole("checkbox")).toHaveCount(0);
    await expect(registerButton(page)).toBeDisabled();
  });

  test("reports a failed discovery", async ({ page }) => {
    await mockBackend(page);
    await page.route("**/docker-api/discover-containers/", (route) =>
      route.fulfill(json({ error: "boom" }, 500))
    );
    await page.goto("/register-model");

    await expect(toast(page, "Failed to discover containers")).toBeVisible();
    await expect(registerButton(page)).toBeDisabled();
  });

  test("explains when docker-control is unreachable", async ({ page }) => {
    const errors = collectPageErrors(page);
    await mockRegisterEndpoints(page, { containers: [] });
    await page.route("**/docker-api/discover-containers/", (route) =>
      route.fulfill({
        ...json([]),
        headers: {
          "X-Docker-Control-Status": "unreachable",
          "Access-Control-Expose-Headers": "X-Docker-Control-Status",
        },
      })
    );
    await page.goto("/register-model");

    await expect(page.getByText("Docker Control Unavailable")).toBeVisible();
    await expect(
      page.getByText(/Cannot reach docker-control-service/)
    ).toBeVisible();
    await expect(
      page.getByText(/No unregistered model containers found/)
    ).toHaveCount(0);
    await expect(toast(page, "Failed to discover containers")).toHaveCount(0);
    await expect(registerButton(page)).toBeDisabled();
    expect(errors).toEqual([]);
  });

  test("explains when docker-control is unconfigured", async ({ page }) => {
    const errors = collectPageErrors(page);
    await mockRegisterEndpoints(page, { containers: [] });
    await page.route("**/docker-api/discover-containers/", (route) =>
      route.fulfill({
        ...json([]),
        headers: {
          "X-Docker-Control-Status": "unconfigured",
          "Access-Control-Expose-Headers": "X-Docker-Control-Status",
        },
      })
    );
    await page.goto("/register-model");

    await expect(page.getByText("Docker Control Disabled")).toBeVisible();
    await expect(page.getByText(/--skip-docker-control/)).toBeVisible();
    await expect(
      page.getByText(/No unregistered model containers found/)
    ).toHaveCount(0);
    await expect(registerButton(page)).toBeDisabled();
    expect(errors).toEqual([]);
  });

  test("recovers container list on Refresh after docker-control outage", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    let attempt = 0;
    await mockRegisterEndpoints(page);
    await page.route("**/docker-api/discover-containers/", (route) => {
      attempt += 1;
      if (attempt === 1) {
        return route.fulfill({
          ...json([]),
          headers: {
            "X-Docker-Control-Status": "unreachable",
            "Access-Control-Expose-Headers": "X-Docker-Control-Status",
          },
        });
      }
      return route.fulfill(json(CONTAINERS));
    });
    await page.goto("/register-model");

    await expect(page.getByText("Docker Control Unavailable")).toBeVisible();
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(checkbox(page, /vllm-llama/)).toBeVisible();
    await expect(page.getByText("Docker Control Unavailable")).toHaveCount(0);
    expect(errors).toEqual([]);
  });

  test("Back returns to deployments", async ({ page }) => {
    await mockRegisterEndpoints(page);
    await page.goto("/register-model");

    await page.getByRole("button", { name: "Back" }).click();
    await expect(page).toHaveURL(/\/models-deployed$/);
  });
});

const LOGS = {
  logs: [
    {
      name: "backend_logs",
      type: "directory",
      children: [
        { name: "2026-01-02_10-30-00_backend.log", type: "file" },
        { name: "notes.txt", type: "file" },
      ],
    },
    {
      name: "model_run_logs",
      type: "directory",
      children: [{ name: "readme.md", type: "file" }],
    },
    { name: "2026-03-01-08_00_00_older_log.txt", type: "file" },
    { name: "2026-03-05-08_00_00_newer_log.txt", type: "file" },
    { name: "config.json", type: "file" },
  ],
};

async function mockLogs(page: Page, body: unknown = LOGS) {
  await mockBackend(page);
  await page.route("**/logs-api/", (route) => route.fulfill(json(body)));
}

// the rows of the list, top to bottom, by their visible text
const rows = (page: Page) => page.getByRole("list").first().getByRole("button");

test.describe("logs page", () => {
  test("lists only log files and the folders that hold one", async ({
    page,
  }) => {
    const errors = collectPageErrors(page);
    await mockLogs(page);
    await page.goto("/logs");

    await expect(page.getByText("Log Files")).toBeVisible();
    await expect(page.getByRole("button", { name: /newer_log/ })).toBeVisible();
    await expect(page.getByRole("button", { name: /older_log/ })).toBeVisible();
    await expect(
      page.getByRole("button", { name: /backend_logs/ })
    ).toBeVisible();
    // not logs: a file with another name, and a folder with no log in it
    await expect(page.getByText("config.json")).toHaveCount(0);
    await expect(page.getByText("model_run_logs")).toHaveCount(0);

    expect(errors).toEqual([]);
  });

  test("expands and collapses a folder", async ({ page }) => {
    await mockLogs(page);
    await page.goto("/logs");

    const folder = page.getByRole("button", { name: /backend_logs/ });
    await expect(folder).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByText("backend.log")).toHaveCount(0);

    await folder.click();
    await expect(folder).toHaveAttribute("aria-expanded", "true");
    // the file's name and the time it was written, without the notes next to it
    await expect(page.getByText("backend.log")).toBeVisible();
    await expect(page.getByText("2026-01-02 10:30:00")).toBeVisible();
    await expect(page.getByText("notes.txt")).toHaveCount(0);

    await folder.click();
    await expect(folder).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByText("backend.log")).toHaveCount(0);
  });

  test("sorts by date, newest first until toggled", async ({ page }) => {
    await mockLogs(page, {
      logs: [
        { name: "2026-03-01-08_00_00_middle_log.txt", type: "file" },
        { name: "2026-03-05-08_00_00_newest_log.txt", type: "file" },
        { name: "2026-02-10-08_00_00_oldest_log.txt", type: "file" },
      ],
    });
    await page.goto("/logs");

    const sort = page.getByRole("button", { name: /Sort by date/ });
    await expect(sort).toHaveAccessibleName(/newest first/);
    await expect(rows(page).nth(0)).toContainText("newest_log");
    await expect(rows(page).nth(1)).toContainText("middle_log");
    await expect(rows(page).nth(2)).toContainText("oldest_log");

    await sort.click();
    await expect(sort).toHaveAccessibleName(/oldest first/);
    await expect(rows(page).nth(0)).toContainText("oldest_log");
    await expect(rows(page).nth(1)).toContainText("middle_log");
    await expect(rows(page).nth(2)).toContainText("newest_log");
  });

  test("opens a log file in a new tab", async ({ page }) => {
    await mockLogs(page);
    await page.goto("/logs");
    await page.evaluate(() => {
      (window as unknown as { opened: unknown[][] }).opened = [];
      window.open = (...args: unknown[]) => {
        (window as unknown as { opened: unknown[][] }).opened.push(args);
        return null;
      };
    });

    await page.getByRole("button", { name: /newer_log/ }).click();
    await page.getByRole("button", { name: /backend_logs/ }).click();
    await page.getByRole("button", { name: /backend\.log/ }).click();

    expect(
      await page.evaluate(
        () => (window as unknown as { opened: unknown[][] }).opened
      )
    ).toEqual([
      [
        "/logs-api/2026-03-05-08_00_00_newer_log.txt/",
        "_blank",
        "noopener,noreferrer",
      ],
      [
        // a file in a folder is addressed by its encoded path
        "/logs-api/backend_logs%2F2026-01-02_10-30-00_backend.log/",
        "_blank",
        "noopener,noreferrer",
      ],
    ]);
  });

  test("says so when there are no log files", async ({ page }) => {
    await mockLogs(page, { logs: [] });
    await page.goto("/logs");

    await expect(page.getByText("No log files found")).toBeVisible();
  });
});
