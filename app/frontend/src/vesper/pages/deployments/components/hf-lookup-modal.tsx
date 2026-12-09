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
import { copyToClipboard } from "@/src/utils/clipboard";
import { getErrorMessage } from "@/src/utils/errors";
import { ModelLogo } from "@/src/vesper/components/model-logo";
import {
  useHfLookup,
  type HfLookup,
  type HfLookupElsewhere,
  type HfRepoFacts,
} from "@/src/vesper/hooks/use-hf-lookup";
import type { ChipStatus } from "@/src/types/chipStatus";
import type { CatalogModel, DeploymentItem } from "@/src/vesper/types";
import { formatFileSize } from "@/src/vesper/utils/format";
import { hfPageUrl, parseModelInput } from "@/src/vesper/utils/hf-input";
import { getModelTask } from "@/src/vesper/utils/models";
import { getCatalogAction } from "../utils";

const LINK_CLASS = "underline text-vesper-text-link-default";
const TT_CLI_URL = "https://github.com/tenstorrent/tt-cli";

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
  if (facts.access_status === "auth_failed")
    return "Your saved Hugging Face token is invalid";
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

interface MatchActions {
  chipStatus: ChipStatus | null;
  /** Deploys in flight, by catalog model id */
  inFlightByModel: Map<string, DeploymentItem>;
  onDeploy(model: CatalogModel): void;
  onOpenDeployment(item: DeploymentItem): void;
}

function Matches({
  matches,
  chipStatus,
  inFlightByModel,
  onDeploy,
  onOpenDeployment,
}: MatchActions & { matches: CatalogModel[] }) {
  return (
    <ul className="flex flex-col gap-vesper-3">
      {matches.map((model) => {
        // the same rules as the model's catalog card
        const action = getCatalogAction(
          model,
          chipStatus,
          inFlightByModel.get(model.id)
        );
        // a deploy already in flight can always be opened, as on the card
        const incompatible = model.is_compatible === false && !action.inFlight;
        const note = action.inFlight
          ? "Deploying now"
          : incompatible
            ? null
            : action.disabledReason;
        return (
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
              {note && (
                <Typography
                  variant="copy-xs"
                  className="text-vesper-text-secondary"
                >
                  {note}
                </Typography>
              )}
            </div>
            <Button
              size="sm"
              variant={action.inFlight ? "tertiary" : "primary"}
              disabled={incompatible || action.disabled}
              onClick={() =>
                action.inFlight
                  ? onOpenDeployment(action.inFlight)
                  : onDeploy(model)
              }
            >
              {action.inFlight ? "View" : "Deploy"}
            </Button>
          </li>
        );
      })}
    </ul>
  );
}

function fitText(fits: boolean | null, boards: string[]) {
  if (fits === true) return "Runs on this board";
  const list = boards.join(", ");
  if (fits === false) return `Needs ${list}`;
  return list ? `Boards: ${list}` : "Board not listed";
}

function ServeCommand({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex w-full min-w-0 items-center gap-vesper-2 rounded-vesper-1 bg-vesper-tint-neutral-200 px-vesper-3 py-vesper-1">
      {/* wraps rather than overflowing: a repo id can be ~190 characters */}
      <code className="flex-1 min-w-0 whitespace-pre-wrap break-all font-vesper-mono text-sm text-vesper-text-primary">
        {command}
      </code>
      <Button
        className="shrink-0"
        size="sm"
        variant="tertiary"
        aria-label={`Copy ${command}`}
        onClick={async () => {
          if ((await copyToClipboard(command)) === null) {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
          }
        }}
      >
        {copied ? "Copied" : "Copy"}
      </Button>
    </div>
  );
}

function ElsewhereRow({
  title,
  tags,
  fit,
  note,
  command,
}: {
  title: ReactNode;
  tags: string[];
  fit: string;
  note?: string;
  command: string;
}) {
  return (
    <li className="flex min-w-0 flex-col gap-vesper-2 rounded-vesper-2 border border-vesper-border-secondary p-vesper-4">
      <Typography
        variant="label-md"
        className="min-w-0 break-all text-vesper-text-primary"
      >
        {title}
      </Typography>
      <div className="flex flex-wrap items-center gap-vesper-2">
        {tags.map((tag) => (
          <Tag key={tag} size="sm">
            {tag}
          </Tag>
        ))}
        <Typography variant="copy-xs" className="text-vesper-text-tertiary">
          {fit}
        </Typography>
      </div>
      {note && (
        <Typography variant="copy-xs" className="text-vesper-text-secondary">
          {note}
        </Typography>
      )}
      <ServeCommand command={command} />
    </li>
  );
}

function hasElsewhere(elsewhere: HfLookupElsewhere | undefined) {
  return (
    !!elsewhere && elsewhere.tt_cli.length + elsewhere.community.length > 0
  );
}

/** tt-cli catalog models and tt-model-manager bundles for the repo */
function Elsewhere({ elsewhere }: { elsewhere: HfLookupElsewhere }) {
  const statusTag = (status: string | null) =>
    status ? [status.charAt(0) + status.slice(1).toLowerCase()] : [];
  return (
    <div className="flex flex-col gap-vesper-3">
      <Typography variant="label-md" className="text-vesper-text-primary">
        Other ways to run it
      </Typography>
      <ul className="flex flex-col gap-vesper-3">
        {elsewhere.tt_cli.map((model) => (
          <ElsewhereRow
            key={`tt-cli:${model.name}`}
            title={model.name}
            tags={["tt-cli catalog", ...statusTag(model.status)]}
            fit={fitText(model.fits, model.boards)}
            command={model.serve_command}
          />
        ))}
        {elsewhere.community.map((bundle) => (
          <ElsewhereRow
            key={`community:${bundle.repo}`}
            title={
              <a
                href={bundle.url}
                target="_blank"
                rel="noopener noreferrer"
                className={LINK_CLASS}
              >
                {bundle.repo}
              </a>
            }
            tags={[
              "Community",
              bundle.verified ? "Verified" : "Not verified by Tenstorrent",
            ]}
            fit={fitText(bundle.fits, bundle.boards)}
            note={
              bundle.linked
                ? undefined
                : "Named like this model; its card doesn't say which model it was built from."
            }
            command={bundle.serve_command}
          />
        ))}
      </ul>
      <Typography variant="copy-xs" className="text-vesper-text-tertiary">
        {elsewhere.tt_cli_available === true ? (
          "Run these in a terminal with tt-cli, which is installed on this machine."
        ) : elsewhere.tt_cli_available === null ? (
          <>
            Run these in a terminal with{" "}
            <a
              href={TT_CLI_URL}
              target="_blank"
              rel="noopener noreferrer"
              className={LINK_CLASS}
            >
              tt-cli
            </a>
            , Tenstorrent&apos;s command-line tool.
          </>
        ) : (
          <>
            These run with{" "}
            <a
              href={TT_CLI_URL}
              target="_blank"
              rel="noopener noreferrer"
              className={LINK_CLASS}
            >
              tt-cli
            </a>
            , Tenstorrent&apos;s command-line tool, which isn&apos;t installed
            on this machine.
          </>
        )}
        {elsewhere.community.some((b) => !b.verified) &&
          " A bundle Tenstorrent hasn't verified asks you to confirm before it serves."}
      </Typography>
    </div>
  );
}

function LookupResult({
  repo,
  data,
  ...actions
}: MatchActions & {
  repo: string;
  data: HfLookup;
}) {
  const navigate = useNavigate();
  const { hf, matches, elsewhere } = data;
  const other = hasElsewhere(elsewhere);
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
          <Matches matches={matches} {...actions} />
        </>
      ) : (
        <Admonition variant="info" size="sm" subtle>
          {data.catalog_error
            ? `${data.catalog_error} Try again once the backend can list models.`
            : other
              ? "TT-Studio can't deploy this model yet, but there are other ways to run it on Tenstorrent hardware."
              : elsewhere?.tt_cli_available === true &&
                  !elsewhere.community_error
                ? "Neither TT-Studio nor tt-cli can serve this model yet, and there are no community builds of it on Hugging Face."
                : "TT-Studio can only deploy models that tt-inference-server supports, and this one isn't among them yet."}
        </Admonition>
      )}

      {elsewhere && other && <Elsewhere elsewhere={elsewhere} />}

      {elsewhere?.community_error && (
        <Typography variant="copy-xs" className="text-vesper-text-tertiary">
          {elsewhere.community_error}
        </Typography>
      )}

      {hf.error && (
        <Admonition variant="warning" size="sm" subtle>
          {hf.error}
        </Admonition>
      )}

      {hf.exists === false &&
        (matches.length > 0 ? (
          // the catalog knows it, so the repo was likely renamed or made private
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            Hugging Face doesn&apos;t list {repo} publicly right now, so its
            details aren&apos;t shown here.
          </Typography>
        ) : (
          <Admonition variant="warning" size="sm" subtle>
            Hugging Face has no public model named {repo}. Check the link; a
            private repo only shows up for a token that can read it.
          </Admonition>
        ))}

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
  chipStatus,
  inFlightByModel,
  onSelectModel,
  onSelectDeployment,
}: {
  open: boolean;
  onOpenChange(open: boolean): void;
  chipStatus: ChipStatus | null;
  /** Deploys in flight, by catalog model id */
  inFlightByModel: Map<string, DeploymentItem>;
  /** Starts the deploy flow for a catalog match */
  onSelectModel(model: CatalogModel): void;
  /** Opens a match's deploy that is already in flight */
  onSelectDeployment(item: DeploymentItem): void;
}) {
  const [text, setText] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [repo, setRepo] = useState<string | null>(null);
  const lookup = useHfLookup(repo);

  const submit = () => {
    const parsed = parseModelInput(text);
    setInvalid(parsed === null);
    // the same repo again: ask again, e.g. after a failure
    if (parsed && parsed.toLowerCase() === repo?.toLowerCase()) {
      void lookup.refetch();
    }
    setRepo(parsed);
  };

  // start fresh next time it opens
  const close = () => {
    setText("");
    setInvalid(false);
    setRepo(null);
    onOpenChange(false);
  };

  return (
    <Modal
      open={open}
      onOpenChange={(next) => (next ? onOpenChange(true) : close())}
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
          {lookup.isFetching || lookup.isPending ? (
            <Skeleton height={120} className="rounded-vesper-2" />
          ) : lookup.isError ? (
            <Admonition variant="danger" size="sm">
              Couldn't look up {repo}: {describeLookupError(lookup.error)}
            </Admonition>
          ) : (
            <LookupResult
              repo={repo}
              data={lookup.data}
              chipStatus={chipStatus}
              inFlightByModel={inFlightByModel}
              onDeploy={(model) => {
                close();
                onSelectModel(model);
              }}
              onOpenDeployment={(item) => {
                close();
                onSelectDeployment(item);
              }}
            />
          )}
        </div>
      )}
    </Modal>
  );
}
