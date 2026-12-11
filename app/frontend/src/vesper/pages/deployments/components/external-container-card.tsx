// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { IconButton } from "@tenstorrent/vesper/icon-button";
import { Ellipses } from "@tenstorrent/vesper/icons";
import { Menu, type MenuItemProps } from "@tenstorrent/vesper/menu";
import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { Typography } from "@tenstorrent/vesper/typography";
import type { ExternalOccupant } from "@/src/vesper/hooks/use-external-occupants";
import { DeviceNumbers } from "./deployment-card";

/**
 * A read-only card for a container TT-Studio didn't start that holds devices,
 * so every used device in the panel is accounted for.
 */
export function ExternalContainerCard({
  occupant,
  registerable,
  menuItems,
}: {
  occupant: ExternalOccupant;
  /** Whether Register External Model can adopt it */
  registerable: boolean;
  menuItems: MenuItemProps[];
}) {
  const its = occupant.deviceIds.length === 1 ? "its device" : "its devices";
  return (
    <div className="flex flex-col rounded-vesper-2 border border-dashed border-vesper-border-secondary bg-vesper-background-secondary">
      <div className="flex items-center justify-between gap-vesper-3 min-h-6 px-vesper-3 pt-vesper-3">
        <StatusIndicator
          className="[&_.vesper-status-indicator-label]:font-vesper-mono [&_.vesper-status-indicator-label]:text-xs [&_.vesper-status-indicator-label]:text-vesper-text-secondary"
          state="queued"
          label="Started outside TT-Studio"
        />
        {menuItems.length > 0 && (
          <Menu
            as={IconButton}
            size="xs"
            variant="ghost"
            icon={<Ellipses />}
            aria-label={`Actions for ${occupant.name}`}
            align="end"
            items={menuItems}
          />
        )}
      </div>
      <div className="flex flex-col gap-vesper-2 px-vesper-3 py-vesper-6">
        <Typography
          as="span"
          variant="label-md"
          className="text-vesper-text-primary break-all"
        >
          {occupant.name}
        </Typography>
        <Typography variant="copy-xs" className="text-vesper-text-tertiary">
          {registerable
            ? `Register it to use it here, or stop it to free ${its}.`
            : `TT-Studio doesn't manage it. Stop it to free ${its}.`}
        </Typography>
      </div>
      <div className="px-vesper-3 py-vesper-3 border-t border-vesper-border-tertiary">
        <DeviceNumbers deviceIds={occupant.deviceIds} />
      </div>
    </div>
  );
}
