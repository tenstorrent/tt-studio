// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Select, type SelectItem } from "@tenstorrent/vesper/select";
import { Typography } from "@tenstorrent/vesper/typography";
import type { DeployedModelSummary } from "@/src/api/modelsDeployedApis";
import { NATIVE_CHOICE } from "../constants";

/**
 * The native choice, then each deployed model. A model is identified by its
 * Hugging Face id, so two deployments of one model collapse into one option
 * (the dropdown needs unique values).
 */
function toOptions(nativeLabel: string, models: DeployedModelSummary[]) {
  const options = new Map<string, SelectItem>([
    [NATIVE_CHOICE, { value: NATIVE_CHOICE, label: nativeLabel }],
  ]);
  for (const model of models) {
    const value = model.hfModelId ?? model.modelName;
    if (!options.has(value)) {
      options.set(value, { value, label: model.modelName });
    }
  }
  return [...options.values()];
}

/**
 * "Native vs. one of my deployed models" dropdown shown on a card before
 * launch: one instance each for the embedding, STT, TTS and image pickers.
 */
export function CompanionModelPicker({
  label,
  nativeLabel,
  models,
  value,
  onChange,
}: {
  label: string;
  nativeLabel: string;
  models: DeployedModelSummary[];
  value: string;
  onChange(value: string): void;
}) {
  return (
    <label className="flex flex-col gap-vesper-2">
      <Typography
        as="span"
        variant="label-xs"
        className="text-vesper-text-secondary"
      >
        {label}
      </Typography>
      <Select
        size="sm"
        aria-label={label}
        value={value}
        onValueChange={(next) => next && onChange(next)}
        options={toOptions(nativeLabel, models)}
      />
    </label>
  );
}
