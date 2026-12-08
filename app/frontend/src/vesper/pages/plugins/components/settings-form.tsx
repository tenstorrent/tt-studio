// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Spinner } from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Switch } from "@tenstorrent/vesper/switch";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";
import { addToast } from "@tenstorrent/vesper/toast";
import { getPluginSettings, savePluginSettings } from "@/src/plugins/api";
import type { PluginInfo, PluginSettingInfo, PluginSettingValue } from "@/src/plugins/types";
import { getErrorMessage } from "@/src/utils/errors";

type Draft = Record<string, string | boolean>;

const toInput = (v: PluginSettingValue | undefined) => (v === null || v === undefined ? "" : String(v));

function parseValue(setting: PluginSettingInfo, raw: string | boolean): PluginSettingValue {
  if (setting.type === "bool") return Boolean(raw);
  const text = String(raw).trim();
  if (setting.type === "int") return text === "" ? null : Number.parseInt(text, 10);
  if (setting.type === "float") return text === "" ? null : Number.parseFloat(text);
  return String(raw);
}

/** The plugin's settings as a form. Secrets show only whether they're set; a blank secret keeps its value. */
export function PluginSettingsForm({ plugin }: { plugin: PluginInfo }) {
  const queryClient = useQueryClient();
  const queryKey = useMemo(() => ["plugin-settings", plugin.id], [plugin.id]);
  const settings = useQuery({ queryKey, queryFn: () => getPluginSettings(plugin.id) });
  const [draft, setDraft] = useState<Draft>({});
  const [initial, setInitial] = useState<Draft>({});

  useEffect(() => {
    if (!settings.data) return;
    const next: Draft = {};
    for (const s of plugin.settings) {
      if (s.type === "secret") next[s.key] = "";
      else if (s.type === "bool") next[s.key] = Boolean(settings.data.values[s.key]);
      else next[s.key] = toInput(settings.data.values[s.key]);
    }
    setDraft(next);
    setInitial(next);
  }, [settings.data, plugin.settings]);

  const save = useMutation({
    mutationFn: (values: Record<string, PluginSettingValue>) => savePluginSettings(plugin.id, values),
    onSuccess: (data) => {
      queryClient.setQueryData(queryKey, data);
      addToast({ variant: "success", content: `Saved ${plugin.name} settings` });
    },
    onError: (e) => addToast({ variant: "danger", content: getErrorMessage(e) }),
  });

  const dirty = plugin.settings.some((s) => draft[s.key] !== initial[s.key]);

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    const values: Record<string, PluginSettingValue> = {};
    for (const s of plugin.settings) {
      const raw = draft[s.key];
      if (raw === undefined || raw === initial[s.key]) continue;
      if (s.type === "secret" && raw === "") continue;
      values[s.key] = parseValue(s, raw);
    }
    save.mutate(values);
  };

  if (settings.isPending) {
    return (
      <div className="flex flex-col gap-vesper-4">
        {plugin.settings.map((s) => (
          <Skeleton key={s.key} height={56} className="rounded-vesper-2" />
        ))}
      </div>
    );
  }
  if (settings.error) {
    return (
      <Admonition variant="danger" size="sm">
        Couldn't load settings: {getErrorMessage(settings.error)}
      </Admonition>
    );
  }

  const secretsSet = new Set(settings.data?.secrets_set ?? []);
  const busy = save.isPending;

  return (
    <form
      onSubmit={onSubmit}
      className="flex flex-col gap-vesper-6 rounded-vesper-2 border border-vesper-border-tertiary p-vesper-6"
    >
      {plugin.settings.map((s) =>
        s.type === "bool" ? (
          <div key={s.key} className="flex flex-col gap-vesper-1">
            <Switch
              label={s.label || s.key}
              checked={Boolean(draft[s.key])}
              disabled={busy}
              onChange={(e) => setDraft((d) => ({ ...d, [s.key]: e.target.checked }))}
            />
            {s.description && (
              <Typography variant="copy-xs" className="text-vesper-text-tertiary">
                {s.description}
              </Typography>
            )}
          </div>
        ) : (
          <label key={s.key} className="flex flex-col gap-vesper-2">
            <span className="flex items-baseline justify-between gap-vesper-2">
              <Typography variant="label-sm" className="text-vesper-text-primary">
                {s.label || s.key}
              </Typography>
              {s.type === "secret" && (
                <Typography variant="label-xs" className="text-vesper-text-tertiary">
                  {secretsSet.has(s.key) ? "Set" : "Not set"}
                </Typography>
              )}
            </span>
            <TextInput
              type={s.type === "secret" ? "password" : s.type === "int" || s.type === "float" ? "number" : "text"}
              autoComplete={s.type === "secret" ? "new-password" : "off"}
              placeholder={
                s.type === "secret"
                  ? secretsSet.has(s.key)
                    ? "Leave blank to keep the saved value"
                    : "Not set"
                  : s.default !== null && s.default !== undefined && s.default !== ""
                    ? `Default: ${s.default}`
                    : undefined
              }
              value={String(draft[s.key] ?? "")}
              disabled={busy}
              onChange={(e) => setDraft((d) => ({ ...d, [s.key]: e.target.value }))}
            />
            {s.description && (
              <Typography variant="copy-xs" className="text-vesper-text-tertiary">
                {s.description}
              </Typography>
            )}
          </label>
        )
      )}
      <div className="flex items-center justify-end gap-vesper-4">
        {dirty && !busy && (
          <Button type="button" variant="tertiary" onClick={() => setDraft(initial)}>
            Discard
          </Button>
        )}
        <Button
          type="submit"
          disabled={busy || !dirty}
          iconLeft={busy ? <Spinner className="animate-spin" /> : undefined}
        >
          {busy ? "Saving" : "Save changes"}
        </Button>
      </div>
    </form>
  );
}
