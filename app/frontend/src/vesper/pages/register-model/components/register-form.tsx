// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useState } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Checkbox } from "@tenstorrent/vesper/checkbox";
import { Reset, Spinner } from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  discoverContainersWithStatus,
  fetchModelCatalog,
  registerExternalModel,
  type CatalogModel,
  type DiscoveredContainer,
  type DockerControlDiscoveryStatus,
} from "@/src/api/modelsDeployedApis";
import { cn } from "@/src/lib/utils";
import { EmptyPill } from "@/src/vesper/components/empty-pill";
import { EMPTY_IDENTITY, type Identity } from "../utils";
import { ContainerRow } from "./container-row";

/** Pick running containers and register them with TT-Studio. */
export function RegisterForm({ onSuccess }: { onSuccess(): void }) {
  const [containers, setContainers] = useState<DiscoveredContainer[]>([]);
  const [dockerControlStatus, setDockerControlStatus] =
    useState<DockerControlDiscoveryStatus>("ok");
  const [loadingContainers, setLoadingContainers] = useState(true);
  // Catalog for HF model ID matching
  const [catalog, setCatalog] = useState<CatalogModel[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [identities, setIdentities] = useState<Record<string, Identity>>({});
  const [submitting, setSubmitting] = useState(false);

  const loadContainers = useCallback(async () => {
    setLoadingContainers(true);
    try {
      const { containers: result, dockerControlStatus: controlStatus } =
        await discoverContainersWithStatus();
      setContainers(result);
      setDockerControlStatus(controlStatus);
      // Keep only selections whose container is still listed.
      setSelected(
        (prev) => new Set(result.map((c) => c.id).filter((id) => prev.has(id)))
      );
    } catch {
      addToast({ variant: "danger", content: "Failed to discover containers" });
      setContainers([]);
      setDockerControlStatus("ok");
    } finally {
      setLoadingContainers(false);
    }
  }, []);

  useEffect(() => {
    loadContainers();
    fetchModelCatalog()
      .then(setCatalog)
      .catch(() => setCatalog([]));
  }, [loadContainers]);

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const allSelected =
    containers.length > 0 && selected.size === containers.length;
  const toggleAll = () =>
    setSelected(allSelected ? new Set() : new Set(containers.map((c) => c.id)));

  const setIdentity = (id: string, patch: Partial<Identity>) =>
    setIdentities((prev) => ({
      ...prev,
      [id]: { ...(prev[id] ?? EMPTY_IDENTITY), ...patch },
    }));

  const canSubmit = selected.size > 0 && !submitting;

  // One request per container, in turn: each registration writes the shared
  // deployment store and connects its container to tt_studio_network.
  const handleSubmit = useCallback(async () => {
    if (!canSubmit) return;
    setSubmitting(true);
    let failed = 0;
    try {
      for (const container of containers.filter((c) => selected.has(c.id))) {
        const identity = identities[container.id] ?? EMPTY_IDENTITY;
        try {
          const result = await registerExternalModel({
            container_id: container.id,
            model_type: identity.modelType,
            model_name: identity.modelName.trim(),
            hf_model_id: identity.hfModelId.trim() || undefined,
          });
          if (result.status === "success") {
            const corrections = result.corrections ?? [];
            addToast({
              variant: "success",
              content:
                corrections.length > 0
                  ? `Registered ${result.container_name}. ${corrections.join(". ")}`
                  : `Registered ${result.container_name}`,
              timeout: corrections.length > 0 ? 8000 : 5000,
            });
          } else {
            failed += 1;
            addToast({
              variant: "danger",
              content: `${container.name}: ${result.message ?? "Registration failed"}`,
            });
          }
        } catch (err: unknown) {
          failed += 1;
          const anyErr = err as {
            response?: { data?: { message?: string } };
            message?: string;
          };
          const msg =
            anyErr?.response?.data?.message ??
            anyErr?.message ??
            "Registration failed";
          addToast({ variant: "danger", content: `${container.name}: ${msg}` });
        }
      }
    } finally {
      setSubmitting(false);
    }
    // On any failure stay here, with the registered rows gone, so the rest can be retried.
    if (failed === 0) onSuccess();
    else loadContainers();
  }, [canSubmit, containers, selected, identities, onSuccess, loadContainers]);

  return (
    <div className="flex flex-col gap-vesper-4">
      <div className="flex flex-wrap items-center justify-between gap-vesper-4">
        <div className="flex items-baseline gap-vesper-3">
          <Typography
            as="h2"
            variant="label-md-bold"
            className="text-vesper-text-primary"
          >
            Containers
          </Typography>
          {containers.length > 0 && (
            <Typography
              as="span"
              variant="copy-xs"
              className="text-vesper-text-tertiary"
            >
              {selected.size} of {containers.length} selected
            </Typography>
          )}
        </div>
        <div className="flex items-center gap-vesper-4">
          {containers.length > 0 && (
            <Checkbox
              size="sm"
              text="Select all"
              checked={allSelected}
              indeterminate={selected.size > 0 && !allSelected}
              onChange={toggleAll}
            />
          )}
          <Button
            type="button"
            size="sm"
            variant="subtle"
            iconLeft={
              <Reset className={cn(loadingContainers && "animate-spin")} />
            }
            disabled={loadingContainers}
            onClick={loadContainers}
          >
            Refresh
          </Button>
        </div>
      </div>

      {loadingContainers && containers.length === 0 ? (
        <div
          role="status"
          aria-label="Discovering containers"
          className="flex flex-col gap-vesper-2"
        >
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="w-full" height={68} />
          ))}
        </div>
      ) : containers.length === 0 ? (
        <div className="flex flex-col items-center gap-vesper-4 rounded-vesper-2 border border-dashed border-vesper-border-secondary px-vesper-6 py-vesper-12 text-center">
          {dockerControlStatus === "unreachable" ? (
            <>
              <EmptyPill>Docker Control Unavailable</EmptyPill>
              <Admonition
                variant="warning"
                size="sm"
                className="max-w-md text-left"
              >
                Cannot reach docker-control-service, so running containers
                cannot be discovered right now. Check that the service is
                running and click Refresh.
              </Admonition>
            </>
          ) : dockerControlStatus === "unconfigured" ? (
            <>
              <EmptyPill>Docker Control Disabled</EmptyPill>
              <Admonition
                variant="info"
                size="sm"
                className="max-w-md text-left"
              >
                Docker control is not configured (for example, TT-Studio was
                started with --skip-docker-control), so running containers
                cannot be discovered.
              </Admonition>
            </>
          ) : (
            <>
              <EmptyPill>No Containers Found</EmptyPill>
              <Typography
                variant="copy-sm"
                className="max-w-md text-vesper-text-secondary"
              >
                No unregistered model containers found. Make sure the
                model&apos;s container is running with its Tenstorrent devices.
              </Typography>
            </>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-vesper-2">
          {containers.map((c) => (
            <ContainerRow
              key={c.id}
              container={c}
              catalog={catalog}
              selected={selected.has(c.id)}
              onToggle={() => toggle(c.id)}
              identity={identities[c.id] ?? EMPTY_IDENTITY}
              onIdentity={(patch) => setIdentity(c.id, patch)}
            />
          ))}
        </div>
      )}

      <div className="flex justify-end pt-vesper-2">
        <Button
          type="button"
          disabled={!canSubmit}
          iconLeft={submitting && <Spinner className="animate-spin" />}
          onClick={handleSubmit}
        >
          {submitting
            ? "Registering"
            : selected.size > 1
              ? `Register ${selected.size}`
              : "Register"}
        </Button>
      </div>
    </div>
  );
}
