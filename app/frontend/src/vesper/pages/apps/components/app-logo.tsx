// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { MarketplaceApp } from "@/src/api/marketplaceApis";
import { getAppLogo } from "@/src/lib/appLogos";
import { cn } from "@/src/lib/utils";
import { CATEGORY_ICONS, DEFAULT_CATEGORY_ICON } from "../constants";

/** An app's logo, or its category's icon until it has one. */
export function AppLogo({
  app,
  className,
}: {
  app: Pick<MarketplaceApp, "id" | "category">;
  className?: string;
}) {
  const logo = getAppLogo(app.id);
  const FallbackIcon = CATEGORY_ICONS[app.category] ?? DEFAULT_CATEGORY_ICON;

  return (
    // The tile stays white in both themes: several logos are dark marks or use
    // `currentColor`, which resolves to black inside an <img>.
    <span
      className={cn(
        "flex w-11 h-11 shrink-0 items-center justify-center overflow-hidden rounded-vesper-2 border",
        logo
          ? "border-vesper-border-secondary bg-vesper-background-static-white"
          : "border-vesper-border-tertiary bg-vesper-tint-neutral-200",
        className
      )}
    >
      {logo ? (
        <img
          src={logo}
          alt=""
          aria-hidden
          className="w-7 h-7 object-contain"
          loading="lazy"
        />
      ) : (
        <FallbackIcon className="w-5 h-5 text-vesper-icon-secondary" />
      )}
    </span>
  );
}
