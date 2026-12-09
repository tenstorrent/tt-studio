// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Admonition } from "@tenstorrent/vesper/admonition";
import { Chip } from "@tenstorrent/vesper/chip";
import { Code } from "@tenstorrent/vesper/code";
import { Checkmark } from "@tenstorrent/vesper/icons";
import { Typography } from "@tenstorrent/vesper/typography";
import { CopyField } from "@/src/vesper/components/copy-field";

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col gap-vesper-2 min-w-0">
      <Typography
        as="span"
        variant="label-sm"
        className="text-vesper-text-secondary"
      >
        {label}
      </Typography>
      <CopyField label={label} value={value} />
    </div>
  );
}

/**
 * The one endpoint every app talks to: where it is, how to authenticate, and
 * which of the deployed models the setup guides should use.
 */
export function GatewayPanel({
  openaiBase,
  apiKey,
  configured,
  models,
  activeModel,
  onSelectModel,
}: {
  openaiBase: string;
  apiKey: string;
  configured: boolean;
  models: string[];
  activeModel: string;
  onSelectModel(name: string): void;
}) {
  return (
    <section
      aria-labelledby="model-gateway-title"
      className="flex flex-col gap-vesper-6 p-vesper-6 rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-primary"
    >
      <div className="flex flex-col gap-vesper-1">
        <Typography
          as="h3"
          id="model-gateway-title"
          variant="heading-xs"
          className="text-vesper-text-primary"
        >
          Model gateway
        </Typography>
        <Typography variant="copy-sm" className="text-vesper-text-secondary">
          Every app here talks to this one endpoint. Launched apps are wired to
          it automatically.
        </Typography>
      </div>

      {!configured && (
        <Admonition variant="warning" size="sm" subtle>
          <strong>Gateway not configured.</strong> Set{" "}
          <Code>LITELLM_MASTER_KEY</Code> in your <Code>.env</Code> and restart
          TT-Studio to enable apps.
        </Admonition>
      )}

      <div className="grid lg:grid-cols-2 gap-vesper-4">
        <Field label="Base URL (OpenAI)" value={openaiBase} />
        <Field label="API Key" value={apiKey || "(not configured)"} />
      </div>

      <div className="flex flex-col gap-vesper-3">
        <Typography
          as="span"
          variant="label-sm"
          className="text-vesper-text-secondary"
        >
          Model used in setup guides
        </Typography>
        {/* The page-level banner already explains an empty model list, so this
            only fills the gap it leaves rather than repeating the warning. */}
        {models.length === 0 ? (
          <Typography variant="copy-sm" className="text-vesper-text-tertiary">
            Setup guides use <Code>{activeModel}</Code> as a placeholder until a
            model is deployed.
          </Typography>
        ) : (
          <div className="flex flex-wrap gap-vesper-2">
            {models.map((name) => {
              const selected = name === activeModel;
              return (
                <Chip
                  key={name}
                  type="button"
                  size="md"
                  variant="default"
                  selected={selected}
                  iconLeft={selected ? <Checkmark /> : undefined}
                  className="font-vesper-mono"
                  onChange={() => onSelectModel(name)}
                >
                  {name}
                </Chip>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
