// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useState } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Spinner } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { Switch } from "@tenstorrent/vesper/switch";
import {
  TabPanel,
  TabsList,
  TabsRoot,
  TabTrigger,
} from "@tenstorrent/vesper/tabs";
import { Typography } from "@tenstorrent/vesper/typography";
import { useLogStream } from "@/src/hooks/useLogStream";
import { cn } from "@/src/lib/utils";
import { LogViewer } from "@/src/vesper/components/log-viewer";

/** Live logs, events and metrics streamed from a running model container. */
export function ContainerLogsModal({
  open,
  onOpenChange,
  containerId,
  modelName,
}: {
  open: boolean;
  onOpenChange(open: boolean): void;
  containerId: string | null;
  modelName?: string;
}) {
  const [tab, setTab] = useState("logs");
  const [reloadKey, setReloadKey] = useState(0);
  const {
    logs,
    events,
    metrics,
    error,
    isLoading,
    filters,
    setFilters,
    filterLog,
  } = useLogStream(open, containerId, reloadKey);

  const connecting = (
    <Typography
      variant="label-sm-mono"
      className="flex items-center gap-vesper-2 text-vesper-text-tertiary"
    >
      <Spinner className="w-4 h-4 animate-spin" />
      Connecting to the log stream…
    </Typography>
  );

  const metricsEntries = Object.entries(metrics);

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title={modelName ? `Logs: ${modelName}` : "Logs"}
      description="Live output from the model's container."
      width={1040}
      className="text-left"
    >
      {/* scrolls once the modal (and its buttons) would outgrow 90vh; spans
          the modal's full width so the scrollbar sits at its edge */}
      <div
        className={cn(
          "-mx-vesper-6 px-vesper-6 overflow-y-auto",
          error ? "max-h-[calc(90vh-12.5rem)]" : "max-h-[calc(90vh-8rem)]"
        )}
      >
        <div className="flex flex-col gap-vesper-4 pt-vesper-2">
          <div className="flex flex-wrap items-center gap-x-vesper-6 gap-y-vesper-3">
            {isLoading ? (
              <StatusIndicator state="queued" label="Connecting" animated />
            ) : error ? (
              <StatusIndicator state="error" label="Disconnected" />
            ) : (
              <StatusIndicator state="ready" label="Live" animated />
            )}
            <div className="ml-auto flex flex-wrap items-center gap-vesper-6">
              <Switch
                size="sm"
                label="Health checks"
                checked={filters.showHealthChecks}
                onChange={(e) =>
                  setFilters((prev) => ({
                    ...prev,
                    showHealthChecks: e.target.checked,
                  }))
                }
              />
              <Switch
                size="sm"
                label="Metrics"
                checked={filters.showMetrics}
                onChange={(e) =>
                  setFilters((prev) => ({
                    ...prev,
                    showMetrics: e.target.checked,
                  }))
                }
              />
              <Switch
                size="sm"
                label="Errors"
                checked={filters.showErrors}
                onChange={(e) =>
                  setFilters((prev) => ({
                    ...prev,
                    showErrors: e.target.checked,
                  }))
                }
              />
            </div>
          </div>
          {error && (
            <Admonition variant="danger" size="sm">
              {error}
            </Admonition>
          )}
          <TabsRoot variant="secondary" value={tab} onValueChange={setTab}>
            <TabsList>
              <TabTrigger value="logs">
                {`Logs${logs.length ? ` (${logs.length})` : ""}`}
              </TabTrigger>
              <TabTrigger value="events">
                {`Events${events.length ? ` (${events.length})` : ""}`}
              </TabTrigger>
              <TabTrigger value="metrics">Metrics</TabTrigger>
            </TabsList>
            <TabPanel value="logs">
              <LogViewer
                className="h-[52vh] pt-vesper-3"
                lines={logs}
                filter={filterLog}
                emptyState={isLoading ? connecting : undefined}
              />
            </TabPanel>
            <TabPanel value="events">
              <LogViewer
                className="h-[52vh] pt-vesper-3"
                lines={events}
                filter={filterLog}
                emptyState={
                  isLoading ? (
                    connecting
                  ) : (
                    <Typography
                      variant="copy-sm"
                      className="text-vesper-text-tertiary"
                    >
                      No events yet.
                    </Typography>
                  )
                }
              />
            </TabPanel>
            <TabPanel value="metrics">
              <div className="h-[52vh] pt-vesper-3 overflow-auto">
                {metricsEntries.length === 0 ? (
                  <Typography
                    variant="copy-sm"
                    className="text-vesper-text-tertiary"
                  >
                    Metrics collection is not yet supported for this container
                    type.
                  </Typography>
                ) : (
                  <dl className="grid grid-cols-2 md:grid-cols-3 gap-vesper-3">
                    {metricsEntries.map(([name, value]) => (
                      <div
                        key={name}
                        className="flex flex-col gap-vesper-2 rounded-vesper-2 border border-vesper-border-secondary p-vesper-4"
                      >
                        <Typography
                          as="dt"
                          variant="label-xs-mono"
                          className="uppercase text-vesper-text-tertiary"
                        >
                          {name.replace(/_/g, " ")}
                        </Typography>
                        <Typography
                          as="dd"
                          variant="label-lg-bold"
                          className="text-vesper-text-primary"
                        >
                          {typeof value === "number"
                            ? value.toLocaleString()
                            : String(value)}
                        </Typography>
                      </div>
                    ))}
                  </dl>
                )}
              </div>
            </TabPanel>
          </TabsRoot>
        </div>
      </div>
      {error && (
        <div className="flex justify-end gap-vesper-6 mt-vesper-6">
          <Button
            size="lg"
            variant="tertiary"
            onClick={() => onOpenChange(false)}
          >
            Close
          </Button>
          <Button
            size="lg"
            variant="contrast"
            onClick={() => setReloadKey((k) => k + 1)}
          >
            Retry
          </Button>
        </div>
      )}
    </Modal>
  );
}
