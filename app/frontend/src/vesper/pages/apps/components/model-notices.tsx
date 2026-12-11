// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useNavigate } from "react-router-dom";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Code } from "@tenstorrent/vesper/code";
import { Snippet } from "@tenstorrent/vesper/snippet";
import { Typography } from "@tenstorrent/vesper/typography";
import type { UnavailableCodingAgentModel } from "@/src/api/modelsDeployedApis";
import { DEPLOYMENTS_PATH } from "@/src/routes/route-config";

/**
 * No chat model is deployed at all. Apps here talk to deployed models, so
 * they have nothing to answer with, and some can't be launched until one runs.
 */
export function NoChatModelNotice() {
  const navigate = useNavigate();
  return (
    <Admonition
      variant="warning"
      subtle
      ctaAs="button"
      cta={{
        children: "Deploy a chat model",
        onClick: () => navigate(DEPLOYMENTS_PATH),
      }}
    >
      <span className="flex flex-col gap-vesper-1">
        <strong>No chat model is deployed</strong>
        <span>
          Apps here talk to your deployed models, so they have nothing to answer
          with yet, and some cannot be launched until one is running.
        </span>
      </span>
    </Admonition>
  );
}

/**
 * Chat models are deployed, but none can be driven from here yet. Says which
 * and why, rather than claiming nothing is deployed, which would contradict the
 * deployments page and send the user off to deploy a second one.
 */
export function UnusableModelsNotice({
  unavailable,
}: {
  unavailable: UnavailableCodingAgentModel[];
}) {
  // -thinking variants repeat their base model's reason; one row each is enough.
  const rows = unavailable.filter((m) => !m.name.endsWith("-thinking"));
  const relaunchFlags = rows.find((m) => m.relaunch_with)?.relaunch_with;

  return (
    <Admonition variant="warning" subtle>
      <span className="flex flex-col gap-vesper-3">
        <strong>
          {rows.length === 1 ? "A deployed model" : "Deployed models"} cannot be
          used by apps yet
        </strong>
        <ul className="flex flex-col gap-vesper-1">
          {rows.map((model) => (
            <li key={model.name}>
              <Code>{model.name}</Code>{" "}
              {model.reason === "tool_calling_disabled"
                ? "was launched without tool calling; redeploy it from the Deployments page to turn it on"
                : "has not been verified against the apps here yet"}
            </li>
          ))}
        </ul>
        {relaunchFlags && (
          <span className="flex flex-col gap-vesper-2">
            <Typography
              as="span"
              variant="label-xs"
              className="text-vesper-text-secondary"
            >
              Flags a redeploy adds
            </Typography>
            <Snippet className="w-full [&_.vesper-snippet-code]:whitespace-pre-wrap! [&_.vesper-snippet-code]:break-words">
              {relaunchFlags}
            </Snippet>
          </span>
        )}
      </span>
    </Admonition>
  );
}
