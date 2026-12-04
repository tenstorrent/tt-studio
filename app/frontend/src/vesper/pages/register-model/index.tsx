// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { Typography } from "@tenstorrent/vesper/typography";
import { useModels } from "@/src/hooks/useModels";
import { DEPLOYMENTS_PATH } from "@/src/routes/route-config";
import { BackButton } from "@/src/vesper/components/back-button";
import { RegisterForm } from "./components/register-form";

export default function RegisterModelPage() {
  const navigate = useNavigate();
  const { refreshModels } = useModels();

  // After a successful registration, refresh the model list and return to it.
  const handleSuccess = useCallback(() => {
    refreshModels();
    navigate(DEPLOYMENTS_PATH);
  }, [refreshModels, navigate]);

  return (
    <div className="min-h-full flex flex-col p-vesper-4 text-left">
      <BackButton
        onClick={() => navigate(DEPLOYMENTS_PATH)}
        className="self-start"
      />
      <div className="w-full max-w-3xl mx-auto flex flex-col gap-vesper-8 px-vesper-6 py-vesper-10">
        <div className="flex flex-col gap-vesper-2">
          <Typography as="h1" className="sr-only">
            Register External Model
          </Typography>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            Connect running Docker containers to TT-Studio. Select the ones to
            register — each one&apos;s model and devices are detected
            automatically.
          </Typography>
        </div>
        <RegisterForm onSuccess={handleSuccess} />
      </div>
    </div>
  );
}
