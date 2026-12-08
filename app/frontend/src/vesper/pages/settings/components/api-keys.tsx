// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useState } from "react";
import axios from "axios";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { CodeBlock } from "@tenstorrent/vesper/code-block";
import { Add, Spinner, Trash } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { Select } from "@tenstorrent/vesper/select";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Tag } from "@tenstorrent/vesper/tag";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  APP_KEYS_QUERY_KEY,
  createAppKey,
  listAppKeys,
  revokeAppKey,
  updateAppKey,
  type AppKey,
  type AppKeyAuthMode,
  type CreateAppKeyResponse,
} from "@/src/api/appKeysApi";
import { CopyField } from "@/src/vesper/components/copy-field";
import { getErrorMessage } from "@/src/utils/errors";
import {
  EXPIRY_OPTIONS,
  MAX_KEYS,
  NAME_MAX_LENGTH,
  RPM_LIMIT_MAX,
  curlExample,
  expiryDays,
  formatTimestamp,
  openAIBaseUrl,
  parseRpmLimit,
  pythonExample,
} from "../app-keys";

function errorText(err: unknown): string {
  return axios.isAxiosError(err) &&
    typeof err.response?.data?.error === "string"
    ? err.response.data.error
    : getErrorMessage(err);
}

/** Per-app API keys for TT-Studio's OpenAI-compatible endpoint. */
export function ApiKeys() {
  const baseUrl = openAIBaseUrl(window.location.origin);
  const keys = useQuery({
    queryKey: APP_KEYS_QUERY_KEY,
    queryFn: listAppKeys,
  });
  const [created, setCreated] = useState<CreateAppKeyResponse | null>(null);

  return (
    <div className="flex flex-col gap-vesper-8 text-left pt-vesper-8">
      <div className="flex flex-col gap-vesper-2">
        <Typography variant="copy-sm-bold" className="text-vesper-text-primary">
          OpenAI-compatible endpoint
        </Typography>
        <Typography variant="copy-xs" className="text-vesper-text-tertiary">
          Point OpenAI-compatible apps and scripts at this base URL. Give each
          app its own key so you can pause, limit or revoke it on its own.
        </Typography>
        <CopyField value={baseUrl} label="Base URL" />
        {keys.data && <AuthModeNotice mode={keys.data.auth_mode} />}
        <Admonition variant="info" size="sm" subtle>
          Keys identify your apps, set per-app limits and let you cut off an
          app. They don&apos;t protect TT-Studio from people who can open its
          UI: anyone who can reach TT-Studio can manage these keys.
        </Admonition>
        {keys.data?.litellm_enabled && (
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            The LiteLLM gateway on port {keys.data.gateway_port} (used by coding
            agents) is a separate entry point with its own master key; these
            keys don&apos;t apply to it.
          </Typography>
        )}
      </div>

      <Divider />

      {created ? (
        <NewKeySecret created={created} onDone={() => setCreated(null)} />
      ) : (
        <CreateKeyForm
          atLimit={(keys.data?.keys.length ?? 0) >= MAX_KEYS}
          onCreated={setCreated}
        />
      )}

      <Divider />

      <div className="flex flex-col gap-vesper-4">
        <Typography variant="copy-sm-bold" className="text-vesper-text-primary">
          Keys
        </Typography>
        {keys.isPending && <Skeleton className="h-16 w-full" />}
        {keys.isError && (
          <Admonition variant="danger" size="sm" subtle>
            Couldn't load API keys: {errorText(keys.error)}
          </Admonition>
        )}
        {keys.data?.keys.length === 0 && (
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            No keys yet.
          </Typography>
        )}
        {keys.data?.keys.map((key) => (
          <KeyRow
            key={key.id}
            appKey={key}
            onRevoked={(id) => {
              // A revoked key's one-time secret is useless; stop showing it.
              if (created?.key.id === id) setCreated(null);
            }}
          />
        ))}
      </div>

      <Divider />

      <Examples baseUrl={baseUrl} />
    </div>
  );
}

/** What the endpoint currently accepts, from the backend's auth mode. */
function AuthModeNotice({ mode }: { mode: AppKeyAuthMode }) {
  switch (mode) {
    case "open":
      return (
        <Admonition variant="warning" size="sm" subtle>
          No keys yet, and no internal gateway key is set, so the endpoint
          accepts requests without a key. Create a key to require one.
        </Admonition>
      );
    case "upstream_only":
      return (
        <Admonition variant="secondary" size="sm" subtle>
          No keys yet. External apps can&apos;t call this endpoint until you
          create a key for them.
        </Admonition>
      );
    case "keys":
      return (
        <Admonition variant="success" size="sm" subtle>
          Every request to this endpoint needs a valid key.
        </Admonition>
      );
    case "fail_closed":
      return (
        <Admonition variant="danger" size="sm">
          The saved API keys couldn&apos;t be read, so no app key is accepted
          right now. If the file is corrupt, creating a new key moves it aside
          and starts a fresh list; if it can&apos;t be opened (for example, a
          permissions problem), fix that first. The backend logs have details.
        </Admonition>
      );
  }
}

function Divider() {
  return <div className="w-full border-t border-vesper-border-tertiary" />;
}

function CreateKeyForm({
  atLimit,
  onCreated,
}: {
  atLimit: boolean;
  onCreated(created: CreateAppKeyResponse): void;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [expiry, setExpiry] = useState<string>("never");
  const [rpmText, setRpmText] = useState("");

  const rpmLimit = parseRpmLimit(rpmText);
  const trimmedName = name.trim();
  const valid =
    trimmedName.length > 0 &&
    trimmedName.length <= NAME_MAX_LENGTH &&
    rpmLimit !== undefined;

  const create = useMutation({
    mutationFn: createAppKey,
    onSuccess: async (resp) => {
      setName("");
      setExpiry("never");
      setRpmText("");
      onCreated(resp);
      await queryClient.invalidateQueries({ queryKey: APP_KEYS_QUERY_KEY });
    },
    onError: (err) => {
      addToast({
        variant: "danger",
        content: `Couldn't create the key: ${errorText(err)}`,
      });
    },
  });

  return (
    <form
      className="flex flex-col gap-vesper-4"
      autoComplete="off"
      onSubmit={(e) => {
        e.preventDefault();
        if (!valid || create.isPending || atLimit) return;
        create.mutate({
          name: trimmedName,
          expires_in_days: expiryDays(expiry),
          rpm_limit: rpmLimit,
        });
      }}
    >
      <Typography variant="copy-sm-bold" className="text-vesper-text-primary">
        Create a key
      </Typography>
      <TextInput
        aria-label="Key name"
        placeholder="Name, e.g. Open WebUI"
        maxLength={NAME_MAX_LENGTH}
        value={name}
        onChange={(e) => setName(e.target.value)}
        disabled={create.isPending}
      />
      <div className="flex gap-vesper-4">
        <Select
          className="flex-1"
          aria-label="Expiry"
          options={EXPIRY_OPTIONS}
          value={expiry}
          onValueChange={(value) => value && setExpiry(value)}
          disabled={create.isPending}
        />
        <TextInput
          className="flex-1"
          aria-label="Requests per minute limit"
          placeholder="Requests/min (optional)"
          inputMode="numeric"
          variant={rpmLimit === undefined ? "error" : "default"}
          value={rpmText}
          onChange={(e) => setRpmText(e.target.value)}
          disabled={create.isPending}
        />
      </div>
      {rpmLimit === undefined && (
        <Typography variant="copy-xs" className="text-vesper-text-error">
          Enter a whole number from 1 to {RPM_LIMIT_MAX}, or leave it blank.
        </Typography>
      )}
      {atLimit && (
        <Typography variant="copy-xs" className="text-vesper-text-tertiary">
          You have the maximum number of keys. Revoke one to create another.
        </Typography>
      )}
      <div className="flex justify-end">
        <Button
          type="submit"
          disabled={!valid || create.isPending || atLimit}
          iconLeft={
            create.isPending ? <Spinner className="animate-spin" /> : <Add />
          }
        >
          {create.isPending ? "Creating" : "Create key"}
        </Button>
      </div>
    </form>
  );
}

function NewKeySecret({
  created,
  onDone,
}: {
  created: CreateAppKeyResponse;
  onDone(): void;
}) {
  return (
    <div className="flex flex-col gap-vesper-4">
      <Typography variant="copy-sm-bold" className="text-vesper-text-primary">
        Key created: {created.key.name}
      </Typography>
      <Admonition variant="warning" size="sm">
        Copy this key now. You won&apos;t be able to see it again.
      </Admonition>
      <CopyField value={created.secret} label="New API key" />
      <div className="flex justify-end">
        <Button variant="tertiary" onClick={onDone}>
          Done
        </Button>
      </div>
    </div>
  );
}

function KeyRow({
  appKey,
  onRevoked,
}: {
  appKey: AppKey;
  onRevoked(id: string): void;
}) {
  const queryClient = useQueryClient();
  const [confirmRevoke, setConfirmRevoke] = useState(false);

  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: APP_KEYS_QUERY_KEY });

  const togglePause = useMutation({
    mutationFn: () => updateAppKey(appKey.id, { paused: !appKey.paused }),
    onSuccess: refresh,
    onError: (err) =>
      addToast({
        variant: "danger",
        content: `Couldn't update the key: ${errorText(err)}`,
      }),
  });

  const revoke = useMutation({
    mutationFn: () => revokeAppKey(appKey.id),
    onSuccess: async () => {
      setConfirmRevoke(false);
      onRevoked(appKey.id);
      await refresh();
      addToast({
        variant: "success",
        content: `Revoked ${appKey.name}`,
        timeout: 5000,
      });
    },
    onError: (err) =>
      addToast({
        variant: "danger",
        content: `Couldn't revoke the key: ${errorText(err)}`,
      }),
  });

  return (
    <div className="flex flex-col gap-vesper-3 rounded-vesper-2 border border-vesper-border-secondary p-vesper-4">
      <div className="flex items-center justify-between gap-vesper-4">
        <div className="flex min-w-0 items-center gap-vesper-2">
          <Typography
            variant="label-md"
            className="truncate text-vesper-text-primary"
          >
            {appKey.name}
          </Typography>
          {appKey.expired && (
            <Tag size="sm" variant="danger-subtle">
              Expired
            </Tag>
          )}
          {appKey.paused && (
            <Tag size="sm" variant="warning-subtle">
              Paused
            </Tag>
          )}
        </div>
        <div className="flex shrink-0 gap-vesper-2">
          <Button
            size="sm"
            variant="tertiary"
            disabled={togglePause.isPending}
            onClick={() => togglePause.mutate()}
          >
            {appKey.paused ? "Resume" : "Pause"}
          </Button>
          <Button
            size="sm"
            variant="danger"
            iconLeft={<Trash />}
            onClick={() => setConfirmRevoke(true)}
          >
            Revoke
          </Button>
        </div>
      </div>
      <Typography
        variant="copy-xs"
        className="font-vesper-mono text-vesper-text-secondary"
      >
        {appKey.hint}…
      </Typography>
      <div className="grid grid-cols-2 gap-x-vesper-4 gap-y-vesper-1">
        <Detail label="Created" value={formatTimestamp(appKey.created)} />
        <Detail label="Last used" value={formatTimestamp(appKey.last_used)} />
        <Detail
          label="Requests today (UTC)"
          value={appKey.requests_today.toLocaleString()}
        />
        <Detail
          label="Limit"
          value={
            appKey.rpm_limit === null
              ? "No limit"
              : `${appKey.rpm_limit.toLocaleString()} req/min`
          }
        />
        {appKey.expires !== null && (
          <Detail
            label={appKey.expired ? "Expired" : "Expires"}
            value={formatTimestamp(appKey.expires)}
          />
        )}
      </div>
      <Modal
        open={confirmRevoke}
        onOpenChange={(open) => {
          if (!open && !revoke.isPending) setConfirmRevoke(false);
        }}
        title={`Revoke ${appKey.name}?`}
        description="Apps using this key will stop working immediately. This can't be undone."
        width={480}
        className="text-left"
      >
        <div className="flex justify-end gap-vesper-6 mt-vesper-6">
          <Button
            size="lg"
            variant="tertiary"
            disabled={revoke.isPending}
            onClick={() => setConfirmRevoke(false)}
          >
            Cancel
          </Button>
          <Button
            size="lg"
            variant="danger"
            disabled={revoke.isPending}
            iconLeft={
              revoke.isPending ? <Spinner className="animate-spin" /> : null
            }
            onClick={() => revoke.mutate()}
          >
            Revoke key
          </Button>
        </div>
      </Modal>
    </div>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <Typography variant="copy-xs" className="text-vesper-text-tertiary">
      {label}: <span className="text-vesper-text-secondary">{value}</span>
    </Typography>
  );
}

function Examples({ baseUrl }: { baseUrl: string }) {
  const examples = [
    { name: "cURL", lang: "bash", code: curlExample(baseUrl) },
    { name: "Python (openai)", lang: "python", code: pythonExample(baseUrl) },
  ];
  const [name, setName] = useState(examples[0].name);
  const example = examples.find((e) => e.name === name) ?? examples[0];

  return (
    <div className="flex flex-col gap-vesper-4">
      <div className="flex items-center justify-between gap-vesper-4">
        <Typography variant="copy-sm-bold" className="text-vesper-text-primary">
          Example
        </Typography>
        <Select
          className="w-48"
          aria-label="Example"
          options={examples.map((e) => e.name)}
          value={example.name}
          onValueChange={(value) => value && setName(value)}
        />
      </div>
      <CodeBlock key={example.name} lang={example.lang}>
        {example.code}
      </CodeBlock>
    </div>
  );
}
