// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useLocation, useNavigate } from "react-router-dom";
import { Button } from "@tenstorrent/vesper/button";
import { Typography } from "@tenstorrent/vesper/typography";
import { EmptyPill } from "@/src/vesper/components/empty-pill";

/** Shown for any address the app has no page for. */
export default function NotFoundPage() {
  const navigate = useNavigate();
  const { pathname } = useLocation();

  return (
    <div className="min-h-full flex flex-col items-center justify-center gap-vesper-4 p-vesper-10 text-center">
      <EmptyPill>Page not found</EmptyPill>
      <Typography
        variant="copy-sm"
        className="max-w-md text-vesper-text-secondary break-words"
      >
        There's no page at{" "}
        <span className="font-vesper-mono text-vesper-text-primary">
          {pathname}
        </span>
        . The link may be out of date, or the address mistyped.
      </Typography>
      <Button
        type="button"
        size="sm"
        variant="tertiary"
        className="mt-vesper-2"
        onClick={() => navigate("/")}
      >
        Go to the home page
      </Button>
    </div>
  );
}
