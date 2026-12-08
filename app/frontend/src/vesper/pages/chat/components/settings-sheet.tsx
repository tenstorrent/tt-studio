// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { ReactNode } from "react";
import { Button } from "@tenstorrent/vesper/button";
import { Select } from "@tenstorrent/vesper/select";
import { Sheet } from "@tenstorrent/vesper/sheet";
import { Slider } from "@tenstorrent/vesper/slider";
import { Switch } from "@tenstorrent/vesper/switch";
import { TextArea } from "@tenstorrent/vesper/text-area";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  RESEARCH_DEPTHS,
  type ResearchDepth,
  type ResearchStatus,
} from "../research";
import { DEFAULT_SETTINGS, type ModelSettings } from "../use-chat";

function Field({
  label,
  value,
  hint,
  children,
}: {
  label: string;
  value?: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-vesper-3">
      <div className="flex items-center justify-between gap-vesper-3">
        <Typography
          as="span"
          variant="label-sm-bold"
          className="text-vesper-text-primary"
        >
          {label}
        </Typography>
        {value !== undefined && (
          <Typography
            as="span"
            variant="label-sm-mono"
            className="text-vesper-text-secondary"
          >
            {value}
          </Typography>
        )}
      </div>
      {children}
      {hint && (
        <Typography variant="copy-xs" className="text-vesper-text-tertiary">
          {hint}
        </Typography>
      )}
    </div>
  );
}

export function SettingsSheet({
  open,
  onOpenChange,
  settings,
  onChange,
  maxTokensLimit,
  supportsThinking,
  searchAgentAvailable,
  researchStatus,
}: {
  open: boolean;
  onOpenChange(open: boolean): void;
  settings: ModelSettings;
  onChange(settings: ModelSettings): void;
  maxTokensLimit: number;
  supportsThinking: boolean;
  searchAgentAvailable: boolean;
  /** Whether deep research can run on the selected model (undefined while unknown). */
  researchStatus: ResearchStatus | undefined;
}) {
  const set = <K extends keyof ModelSettings>(
    key: K,
    value: ModelSettings[K]
  ) => onChange({ ...settings, [key]: value });

  return (
    <Sheet
      open={open}
      onOpenChange={onOpenChange}
      title="Model parameters"
      description="Applied to every new message in this chat."
      className="text-left"
    >
      <div className="flex flex-col h-full">
        {/* the fields scroll and the buttons stay in view; spans the sheet's
            full width so the scrollbar sits at its edge */}
        <div className="flex-1 min-h-0 -mx-vesper-6 px-vesper-6 overflow-y-auto">
          <div className="flex flex-col gap-vesper-8 py-vesper-2">
            <Field
              label="System prompt"
              hint="Leave blank to use the default prompt, which describes the model and hardware."
            >
              <TextArea
                aria-label="System prompt"
                height={120}
                placeholder="You are a helpful assistant…"
                value={settings.systemPrompt}
                onChange={(e) => set("systemPrompt", e.target.value)}
              />
            </Field>
            <Field
              label="Temperature"
              value={settings.temperature.toFixed(1)}
              hint="Lower values are more focused, higher values more creative."
            >
              <Slider
                thumbAriaLabel="Temperature"
                min={0}
                max={2}
                step={0.1}
                value={settings.temperature}
                onValueChange={(value) => set("temperature", value)}
              />
            </Field>
            <Field
              label="Maximum length"
              value={`${settings.maxTokens} tokens`}
              hint="The most tokens a reply can use."
            >
              <Slider
                thumbAriaLabel="Maximum length"
                min={1}
                max={maxTokensLimit}
                step={1}
                value={Math.min(settings.maxTokens, maxTokensLimit)}
                onValueChange={(value) => set("maxTokens", value)}
              />
            </Field>
            <Field
              label="Top P"
              value={settings.topP.toFixed(2)}
              hint="Nucleus sampling: only consider the most likely tokens up to this probability."
            >
              <Slider
                thumbAriaLabel="Top P"
                min={0}
                max={1}
                step={0.05}
                value={settings.topP}
                onValueChange={(value) => set("topP", value)}
              />
            </Field>
            <Field
              label="Top K"
              value={String(settings.topK)}
              hint="Only sample from this many of the most likely tokens."
            >
              <Slider
                thumbAriaLabel="Top K"
                min={1}
                max={100}
                step={1}
                value={settings.topK}
                onValueChange={(value) => set("topK", value)}
              />
            </Field>
            <Field
              label="Seed"
              hint="0 picks a random seed. Any other value makes replies reproducible."
            >
              <TextInput
                aria-label="Seed"
                type="number"
                min={0}
                value={String(settings.seed)}
                onChange={(e) =>
                  set("seed", Math.max(0, Number(e.target.value) || 0))
                }
              />
            </Field>
            {supportsThinking && (
              <Switch
                label="Thinking"
                checked={settings.thinking}
                onChange={(e) => set("thinking", e.target.checked)}
              />
            )}
            {searchAgentAvailable && (
              <Switch
                label="Web search agent"
                checked={settings.searchAgent}
                onChange={(e) => set("searchAgent", e.target.checked)}
              />
            )}
            <div className="flex flex-col gap-vesper-3">
              <Switch
                label="Deep research"
                checked={settings.deepResearch}
                disabled={!settings.deepResearch && !researchStatus?.ok}
                onChange={(e) => set("deepResearch", e.target.checked)}
              />
              <Typography
                variant="copy-xs"
                className={
                  researchStatus?.level === "block"
                    ? "text-vesper-text-error"
                    : "text-vesper-text-tertiary"
                }
              >
                {researchStatus?.why ||
                  "Answers with a report built from web searches, every claim citing its source."}
              </Typography>
            </div>
            {settings.deepResearch && (
              <Field
                label="Research depth"
                hint={
                  RESEARCH_DEPTHS.find((d) => d.id === settings.researchDepth)
                    ?.about
                }
              >
                <Select
                  size="sm"
                  aria-label="Research depth"
                  options={RESEARCH_DEPTHS.map((d) => ({
                    value: d.id,
                    label: d.label,
                  }))}
                  value={settings.researchDepth}
                  onValueChange={(value) =>
                    value && set("researchDepth", value as ResearchDepth)
                  }
                />
              </Field>
            )}
          </div>
        </div>
        <div className="flex justify-end gap-vesper-4 pt-vesper-6">
          <Button
            size="lg"
            variant="tertiary"
            onClick={() =>
              onChange({
                ...DEFAULT_SETTINGS,
                maxTokens: Math.min(DEFAULT_SETTINGS.maxTokens, maxTokensLimit),
              })
            }
          >
            Reset to defaults
          </Button>
          <Button
            size="lg"
            variant="contrast"
            onClick={() => onOpenChange(false)}
          >
            Done
          </Button>
        </div>
      </div>
    </Sheet>
  );
}
