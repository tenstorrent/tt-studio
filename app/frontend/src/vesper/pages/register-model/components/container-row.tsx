// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect } from "react";
import { Checkbox } from "@tenstorrent/vesper/checkbox";
import { Chip, Spinner } from "@tenstorrent/vesper/icons";
import { Select } from "@tenstorrent/vesper/select";
import { Tag } from "@tenstorrent/vesper/tag";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";
import type {
  CatalogModel,
  DiscoveredContainer,
} from "@/src/api/modelsDeployedApis";
import { useDetectModel } from "@/src/hooks/useDetectModel";
import { cn } from "@/src/lib/utils";
import { formatDeviceLabel } from "@/src/vesper/utils/models";
import {
  MODEL_TYPE_OPTIONS,
  matchCatalog,
  typeLabel,
  type Identity,
} from "../utils";

/**
 * One running container that can be registered: a selectable card showing the
 * model detected in it and the devices it holds. A model detection couldn't
 * name gets optional fields for it once the card is selected.
 */
export function ContainerRow({
  container,
  catalog,
  selected,
  onToggle,
  identity,
  onIdentity,
}: {
  container: DiscoveredContainer;
  catalog: CatalogModel[];
  selected: boolean;
  onToggle(): void;
  identity: Identity;
  onIdentity(patch: Partial<Identity>): void;
}) {
  const { detecting, detected } = useDetectModel(container.id);
  useEffect(() => {
    if (!detected) return;
    onIdentity({
      ...(detected.model_type ? { modelType: detected.model_type } : {}),
      ...(detected.hf_model_id
        ? {
            hfModelId: detected.hf_model_id,
            ...matchCatalog(catalog, detected.hf_model_id),
          }
        : {}),
    });
    // onIdentity is rebuilt every render; only a new detection should apply.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detected, catalog]);

  const image =
    container.image?.split("/").pop()?.split(":")[0] ?? container.image;
  const devices = container.device_ids?.length ? container.device_ids : null;
  const identified = !!identity.modelType;

  return (
    <div
      className={cn(
        "flex flex-col rounded-vesper-2 border bg-vesper-background-primary transition-colors",
        selected
          ? "border-vesper-border-strong bg-vesper-tint-neutral-200"
          : "border-vesper-border-secondary hover:bg-vesper-tint-neutral-100"
      )}
    >
      {/* the card's whole header is the checkbox's label, so all of it selects */}
      <Checkbox
        className="w-full cursor-pointer p-vesper-3 [&_.vesper-checkbox-label]:min-w-0 [&_.vesper-checkbox-label]:flex-1"
        checked={selected}
        onChange={onToggle}
        text={
          <span className="flex min-w-0 flex-col gap-vesper-2">
            <span className="flex min-w-0 items-baseline gap-vesper-3">
              <Typography
                as="span"
                variant="label-md"
                className="truncate text-vesper-text-primary"
              >
                {container.name}
              </Typography>
              <Typography
                as="span"
                variant="label-xs-mono"
                className="truncate text-vesper-text-tertiary"
              >
                {image}
              </Typography>
            </span>
            <span className="flex flex-wrap items-center gap-vesper-2">
              {detecting ? (
                <Typography
                  as="span"
                  variant="copy-xs"
                  className="inline-flex items-center gap-vesper-1 text-vesper-text-tertiary"
                >
                  <Spinner className="h-3 w-3 animate-spin" />
                  Identifying model…
                </Typography>
              ) : identified ? (
                <>
                  <Typography
                    as="span"
                    variant="copy-xs"
                    className="truncate text-vesper-text-secondary"
                  >
                    {identity.catalogMatch ||
                      identity.hfModelId ||
                      identity.modelName ||
                      "custom model"}
                  </Typography>
                  <Tag size="sm" variant="accent-subtle">
                    {typeLabel(identity.modelType)}
                  </Tag>
                </>
              ) : (
                <Typography
                  as="span"
                  variant="copy-xs"
                  className="text-vesper-text-tertiary"
                >
                  Model not identified
                </Typography>
              )}
              {devices?.map((id) => (
                <Tag key={id} size="sm" icon={<Chip />}>
                  {formatDeviceLabel(id)}
                </Tag>
              ))}
            </span>
          </span>
        }
      />

      {/* Last resort for a model detection could not name. Both stay optional: left
          blank, the container registers for status, logs and delete only. */}
      {selected && !detecting && !identified && (
        <div className="grid gap-vesper-3 border-t border-vesper-border-tertiary p-vesper-3 sm:grid-cols-2">
          <TextInput
            size="sm"
            aria-label="Hugging Face model ID"
            placeholder="HuggingFace ID, e.g. meta-llama/Llama-3.1-8B-Instruct"
            value={identity.hfModelId}
            onChange={(e) => onIdentity({ hfModelId: e.target.value })}
            onBlur={() => onIdentity(matchCatalog(catalog, identity.hfModelId))}
          />
          <Select
            size="sm"
            aria-label="Model type"
            placeholder="Model type"
            options={MODEL_TYPE_OPTIONS}
            value={identity.modelType || null}
            onValueChange={(value) => onIdentity({ modelType: value ?? "" })}
          />
          <Typography
            variant="copy-xs"
            className="text-vesper-text-tertiary sm:col-span-2"
          >
            Optional. Left blank, it registers for status, logs and delete only,
            with no chat or TTS page.
          </Typography>
        </div>
      )}
    </div>
  );
}
