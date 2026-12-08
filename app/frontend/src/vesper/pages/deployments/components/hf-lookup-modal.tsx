// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import axios from "axios";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { ArrowUpRight } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Tag } from "@tenstorrent/vesper/tag";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";
import { SETTINGS_PATH } from "@/src/routes/route-config";
import { getErrorMessage } from "@/src/utils/errors";
import { ModelLogo } from "@/src/vesper/components/model-logo";
import {
  useHfLookup,
  type HfLookup,
  type HfRepoFacts,
} from "@/src/vesper/hooks/use-hf-lookup";
import type { CatalogModel } from "@/src/vesper/types";
import { formatFileSize } from "@/src/vesper/utils/format";
import { hfPageUrl, parseModelInput } from "@/src/vesper/utils/hf-input";
import { getModelTask } from "@/src/vesper/utils/models";

const LINK_CLASS = "underline text-vesper-text-link-default";

function describeLookupError(err: unknown) {
  if (axios.isAxiosError(err)) {
    const message = (err.response?.data as { error?: unknown } | undefined)
      ?.error;
    if (typeof message === "string" && message) return message;
  }
  return getErrorMessage(err);
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex justify-between gap-vesper-4">
      <Typography variant="label-sm" className="text-vesper-text-secondary">
        {label}
      </Typography>
      <Typography variant="label-sm" className="text-vesper-text-primary">
        {children}
      </Typography>
    </div>
  );
}

function accessText(facts: HfRepoFacts) {
  if (!facts.gated) return "Open";
  if (facts.has_access) return "Gated, your token has access";
  if (facts.access_status === "no_token") return "Gated, no token saved";
  if (facts.has_access === false) return "Gated, your token has no access";
  return "Gated, access unknown";
}

function HfFacts({ facts }: { facts: HfRepoFacts }) {
  return (
    <div className="flex flex-col gap-vesper-2 rounded-vesper-2 border border-vesper-border-secondary p-vesper-4">
      <Fact label="Size">
        {facts.size_bytes != null
          ? formatFileSize(facts.size_bytes)
          : "Unknown"}
      </Fact>
      <Fact label="Access">{accessText(facts)}</Fact>
      <Fact label="License">{facts.license ?? "Not stated"}</Fact>
      {facts.pipeline_tag && <Fact label="Task">{facts.pipeline_tag}</Fact>}
    </div>
  );
}

function compatibilityText(model: CatalogModel) {
  if (model.is_compatible === null) return "Board not detected";
  if (model.is_compatible) return `Runs on ${model.current_board}`;
  return `Not supported on ${model.current_board}`;
}

function Matches({
  matches,
  onDeploy,
}: {
  matches: CatalogModel[];
  onDeploy(model: CatalogModel): void;
}) {
  return (
    <ul className="flex flex-col gap-vesper-3">
      {matches.map((model) => (
        <li
          key={model.id}
          className="flex items-center gap-vesper-3 rounded-vesper-2 border border-vesper-border-secondary p-vesper-4"
        >
          <ModelLogo
            hfModelId={model.hf_model_id}
            modelName={model.name}
            className="w-6 h-6 shrink-0"
          />
          <div className="flex-1 min-w-0 flex flex-col gap-vesper-1">
            <Typography
              variant="label-md"
              className="text-vesper-text-primary truncate"
            >
              {model.name}
            </Typography>
            <div className="flex flex-wrap items-center gap-vesper-2">
              <Tag size="sm">{getModelTask(model)}</Tag>
              {model.source === "community" && <Tag size="sm">Community</Tag>}
              <Typography
                variant="copy-xs"
                className="text-vesper-text-tertiary"
              >
                {compatibilityText(model)}
              </Typography>
            </div>
          </div>
          <Button
            size="sm"
            disabled={model.is_compatible === false}
            onClick={() => onDeploy(model)}
          >
            Deploy
          </Button>
        </li>
      ))}
    </ul>
  );
}

function LookupResult({
  repo,
  data,
  onDeploy,
}: {
  repo: string;
  data: HfLookup;
  onDeploy(model: CatalogModel): void;
}) {
  const navigate = useNavigate();
  const { hf, matches } = data;
  const pageUrl = hfPageUrl(repo);
  const hfLink = (
    <a
      href={pageUrl}
      target="_blank"
      rel="noopener noreferrer"
      className={LINK_CLASS}
    >
      {repo}
    </a>
  );

  return (
    <div className="flex flex-col gap-vesper-4">
      {matches.length > 0 ? (
        <>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            {hfLink} is in the TT-Studio catalog.
          </Typography>
          <Matches matches={matches} onDeploy={onDeploy} />
        </>
      ) : (
        <Admonition variant="info" size="sm" subtle>
          {data.catalog_error
            ? `${data.catalog_error} Try again once the backend can list models.`
            : "TT-Studio can only deploy models that tt-inference-server supports, and this one isn't among them yet."}
        </Admonition>
      )}

      {hf.error && (
        <Admonition variant="warning" size="sm" subtle>
          {hf.error}
        </Admonition>
      )}

      {hf.exists === false && (
        <Admonition variant="warning" size="sm" subtle>
          Hugging Face has no public model named {repo}. Check the link; a
          private repo only shows up for a token that can read it.
        </Admonition>
      )}

      {hf.exists && (
        <>
          {matches.length === 0 && (
            <Typography
              variant="copy-sm"
              className="text-vesper-text-secondary"
            >
              What Hugging Face says about {hfLink}:
            </Typography>
          )}
          <HfFacts facts={hf} />
          {hf.gated && hf.has_access === false && (
            <Admonition
              variant="warning"
              size="sm"
              subtle
              ctaAs="a"
              cta={{
                children: "Request access",
                href: pageUrl,
                target: "_blank",
                rel: "noopener noreferrer",
              }}
            >
              This model is gated. Accept its license on Hugging Face with the
              account your token belongs to, and save that token in{" "}
              <button
                type="button"
                className={LINK_CLASS}
                onClick={() => navigate(SETTINGS_PATH)}
              >
                Settings → Keys
              </button>
              .
            </Admonition>
          )}
        </>
      )}

      <a
        href={pageUrl}
        target="_blank"
        rel="noopener noreferrer"
        className="self-start inline-flex items-center gap-vesper-1 text-sm text-vesper-text-link-default"
      >
        Open on Hugging Face <ArrowUpRight className="w-4 h-4" />
      </a>
    </div>
  );
}

/**
 * Paste a Hugging Face link (or `owner/name`) to find it in the catalog, or
 * learn why it can't be deployed and what Hugging Face says about it.
 */
export function HfLookupModal({
  open,
  onOpenChange,
  onSelectModel,
}: {
  open: boolean;
  onOpenChange(open: boolean): void;
  /** Starts the deploy flow for a catalog match */
  onSelectModel(model: CatalogModel): void;
}) {
  const [text, setText] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [repo, setRepo] = useState<string | null>(null);
  const lookup = useHfLookup(repo);

  const submit = () => {
    const parsed = parseModelInput(text);
    setInvalid(parsed === null);
    setRepo(parsed);
  };

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title="From Hugging Face"
      description="Paste a Hugging Face model link or an owner/name id to see whether TT-Studio can deploy it."
      width={560}
      className="text-left"
    >
      <form
        className="flex items-start gap-vesper-3 pt-vesper-2"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="flex-1 flex flex-col gap-vesper-1">
          <TextInput
            aria-label="Hugging Face link or owner/name"
            name="hf-model"
            placeholder="https://huggingface.co/owner/name"
            maxLength={512}
            autoComplete="off"
            spellCheck={false}
            variant={invalid ? "error" : "default"}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setInvalid(false);
            }}
          />
          {invalid && (
            <Typography variant="copy-xs" className="text-vesper-text-error">
              That isn't a Hugging Face model link or an owner/name id.
            </Typography>
          )}
        </div>
        <Button type="submit" disabled={!text.trim()}>
          Look up
        </Button>
      </form>

      {repo && (
        <div className="pt-vesper-6">
          {lookup.isPending ? (
            <Skeleton height={120} className="rounded-vesper-2" />
          ) : lookup.isError ? (
            <Admonition variant="danger" size="sm">
              Couldn't look up {repo}: {describeLookupError(lookup.error)}
            </Admonition>
          ) : (
            <LookupResult
              repo={repo}
              data={lookup.data}
              onDeploy={(model) => {
                onOpenChange(false);
                onSelectModel(model);
              }}
            />
          )}
        </div>
      )}
    </Modal>
  );
}
