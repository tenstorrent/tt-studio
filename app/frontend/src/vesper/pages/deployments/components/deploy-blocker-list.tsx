// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Button } from "@tenstorrent/vesper/button";
import { Typography } from "@tenstorrent/vesper/typography";
import { useModelActionsPaused } from "@/src/vesper/hooks/use-model-actions-paused";
import type { DeploymentItem } from "@/src/vesper/types";
import { formatDeviceLabel } from "@/src/vesper/utils/models";
import type { DeployBlocker } from "../deploy-blockers";

/** What can be done about the containers blocking a deploy. */
export interface DeployBlockerActions {
  /** Whether Register External Model can adopt the container */
  isRegisterable(name: string): boolean;
  onStop(blocker: DeployBlocker): void;
  onRegister(blocker: DeployBlocker): void;
  onViewDeployment(deployment: DeploymentItem): void;
}

/**
 * The containers standing in the way of a failed deploy, each with the ways
 * out: stop it, adopt it, or (for one of ours) go to its deployment.
 */
export function DeployBlockerList({
  blockers,
  actions,
}: {
  blockers: DeployBlocker[];
  actions: DeployBlockerActions;
}) {
  const paused = !!useModelActionsPaused();
  if (blockers.length === 0) return null;
  return (
    <div className="flex flex-col gap-vesper-3">
      <Typography variant="copy-xs" className="text-vesper-text-secondary">
        {blockers.length === 1
          ? "Redeploying fails the same way while this is running. Free it up, or dismiss this and pick another model."
          : "Redeploying fails the same way while these are running. Free them up, or dismiss this and pick another model."}
      </Typography>
      <ul className="flex flex-col gap-vesper-2">
        {blockers.map((blocker) => (
          <li
            key={blocker.name}
            className="flex flex-col gap-vesper-3 p-vesper-3 rounded-vesper-1 border border-vesper-border-secondary bg-vesper-background-primary"
          >
            <div className="flex flex-col gap-vesper-1 min-w-0">
              <Typography
                variant="label-sm-mono"
                className="text-vesper-text-primary break-all"
              >
                {blocker.name}
              </Typography>
              <Typography
                variant="label-xs"
                className="text-vesper-text-tertiary"
              >
                {blocker.external
                  ? "Started outside TT-Studio"
                  : "Deployed from TT-Studio"}
                {blocker.deviceIds.length > 0 &&
                  ` · ${blocker.deviceIds
                    .map((id) => formatDeviceLabel(id))
                    .join(", ")}`}
              </Typography>
            </div>
            {(blocker.external || blocker.deployment) && (
              <div className="flex flex-wrap items-center gap-vesper-2">
                {blocker.external ? (
                  <>
                    <Button
                      type="button"
                      size="xs"
                      variant="contrast"
                      disabled={paused}
                      onClick={() => actions.onStop(blocker)}
                    >
                      Stop container
                    </Button>
                    {actions.isRegisterable(blocker.name) && (
                      <Button
                        type="button"
                        size="xs"
                        variant="ghost"
                        onClick={() => actions.onRegister(blocker)}
                      >
                        Register in TT-Studio
                      </Button>
                    )}
                  </>
                ) : (
                  blocker.deployment && (
                    <Button
                      type="button"
                      size="xs"
                      variant="contrast"
                      onClick={() =>
                        actions.onViewDeployment(blocker.deployment!)
                      }
                    >
                      View deployment
                    </Button>
                  )
                )}
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
