// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { MenuItemProps } from "@tenstorrent/vesper/menu";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Typography } from "@tenstorrent/vesper/typography";
import type { ChipStatus } from "@/src/types/chipStatus";
import type { ExternalOccupant } from "@/src/vesper/hooks/use-external-occupants";
import type { DeploymentItem } from "@/src/vesper/types";
import { DeploymentCard } from "./deployment-card";
import { ExternalContainerCard } from "./external-container-card";

export function DeploymentsPanel({
  items,
  externalOccupants,
  isRegisterable,
  loading,
  chipStatus,
  selectedKey,
  isBlocked,
  menuItemsFor,
  externalMenuItemsFor,
  onSelect,
  onCancel,
  onRetry,
  onDismiss,
  onRemoveAndRedeploy,
}: {
  items: DeploymentItem[];
  /** Containers TT-Studio didn't start that hold devices */
  externalOccupants: ExternalOccupant[];
  isRegisterable(name: string): boolean;
  /** Show placeholders for the device counts and the list while loading */
  loading: boolean;
  chipStatus: ChipStatus | null;
  selectedKey: string | null;
  /** Whether a failed deploy would fail again because of a running container */
  isBlocked(item: DeploymentItem): boolean;
  menuItemsFor(item: DeploymentItem): MenuItemProps[];
  externalMenuItemsFor(occupant: ExternalOccupant): MenuItemProps[];
  onSelect(item: DeploymentItem): void;
  onCancel(item: DeploymentItem): void;
  onRetry(item: DeploymentItem): void;
  onDismiss(item: DeploymentItem): void;
  onRemoveAndRedeploy(item: DeploymentItem): void;
}) {
  const total = chipStatus?.total_slots ?? null;
  const used = chipStatus
    ? chipStatus.slots.filter((s) => s.status === "occupied").length
    : null;

  return (
    <aside
      aria-label="Deployments"
      className="w-80 shrink-0 h-full flex flex-col text-left border-r border-vesper-border-tertiary bg-vesper-background-primary"
    >
      <div className="flex flex-col gap-vesper-3 px-vesper-4 py-vesper-5 bg-vesper-background-secondary">
        <Typography
          as="h2"
          variant="label-sm-mono"
          className="font-normal text-vesper-text-primary"
        >
          Devices
        </Typography>
        <Skeleton show={loading}>
          <Typography
            variant="label-xs-mono"
            className="flex gap-vesper-8 text-vesper-text-tertiary"
          >
            <span>Used : {used ?? "-"}</span>
            <span>
              Available : {total !== null && used !== null ? total - used : "-"}
            </span>
          </Typography>
        </Skeleton>
      </div>
      {loading ? (
        // placeholders the height of an active deployment's card; an empty
        // panel would claim nothing is deployed before the list is in
        <div
          aria-busy="true"
          className="flex-1 flex flex-col gap-vesper-6 p-vesper-6"
        >
          <Skeleton height={151} className="rounded-vesper-2" />
          <Skeleton height={151} className="rounded-vesper-2" />
        </div>
      ) : items.length === 0 && externalOccupants.length === 0 ? (
        <div className="flex-1 flex items-center justify-center p-vesper-6">
          <Typography
            variant="label-md-mono"
            className="text-vesper-text-secondary"
          >
            No models deployed
          </Typography>
        </div>
      ) : (
        <ul className="flex-1 overflow-auto flex flex-col gap-vesper-6 p-vesper-6">
          {items.map((item) => (
            <li key={item.key}>
              <DeploymentCard
                item={item}
                selected={item.key === selectedKey}
                blocked={isBlocked(item)}
                menuItems={menuItemsFor(item)}
                onSelect={() => onSelect(item)}
                onCancel={() => onCancel(item)}
                onRetry={() => onRetry(item)}
                onDismiss={() => onDismiss(item)}
                onRemoveAndRedeploy={() => onRemoveAndRedeploy(item)}
              />
            </li>
          ))}
          {/* the rest of the used devices: held by containers started elsewhere */}
          {externalOccupants.map((occupant) => (
            <li key={`external:${occupant.name}`}>
              <ExternalContainerCard
                occupant={occupant}
                registerable={isRegisterable(occupant.name)}
                menuItems={externalMenuItemsFor(occupant)}
              />
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}
