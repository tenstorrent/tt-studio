// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2027 Tenstorrent AI ULC

import type { ReactNode } from "react";
import { KNOWLEDGE_BASE_PATH } from "@/src/routes/route-config";
import { useWorkflowStore } from "../../../store/workflowStore";
import { useRAGCollections } from "../useRAGCollections";

interface Props {
  nodeId: string;
  data: Record<string, unknown>;
}

const collectionPlaceholder = {
  loading: "Loading collections…",
  empty: "No collections available",
  error: "Collections unavailable",
  ready: "Select a collection...",
};

export default function RAGConfigPanel({ nodeId, data }: Props) {
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData);
  const { collections, status } = useRAGCollections();
  const autoSelectedName = data._autoSelectedCollection as string | undefined;

  /** Dismiss the auto-selection banner */
  const dismissBanner = () => {
    updateNodeData(nodeId, { _autoSelectedCollection: undefined });
  };

  /** Manual collection change — clears the auto-select flag */
  const handleCollectionChange = (value: string) => {
    updateNodeData(nodeId, {
      collection_name: value,
      _autoSelectedCollection: undefined,
      _autoSelectAttempted: true,
    });
  };

  return (
    <div className="flex flex-col gap-4">
      {status === "error" && (
        <p
          role="alert"
          className="rounded-lg border border-red-700/60 bg-red-900/50 p-3 text-sm text-red-200"
        >
          Unable to load collections. Reopen the node settings to try again.
        </p>
      )}

      {/* Banner: no collections exist — guide the user to RAG setup */}
      {status === "empty" && (
        <div className="flex items-start gap-2 p-3 bg-yellow-900/50 border border-yellow-700/60 rounded-lg text-sm text-yellow-200">
          <span className="mt-0.5">⚠️</span>
          <p>
            No RAG collections found.{" "}
            <a
              href={KNOWLEDGE_BASE_PATH}
              target="_blank"
              rel="noopener noreferrer"
              className="underline font-semibold hover:text-yellow-100"
            >
              Set up a collection
            </a>{" "}
            to enable retrieval.
          </p>
        </div>
      )}

      {/* Banner: auto-selected notification (dismissible) */}
      {autoSelectedName && status === "ready" && (
        <div className="flex items-start justify-between gap-2 p-3 bg-blue-900/50 border border-blue-700/60 rounded-lg text-sm text-blue-200">
          <p>
            Auto-selected collection{" "}
            <strong className="text-blue-100">
              &apos;{autoSelectedName}&apos;
            </strong>{" "}
            — change it in the node config.
          </p>
          <button
            onClick={dismissBanner}
            className="shrink-0 text-blue-400 hover:text-white transition-colors"
            aria-label="Dismiss"
          >
            ✕
          </button>
        </div>
      )}

      <Field label="Label">
        <input
          type="text"
          value={(data.label as string) || ""}
          onChange={(e) => updateNodeData(nodeId, { label: e.target.value })}
          className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded text-sm text-zinc-200 focus:outline-none focus:ring-1 focus:ring-violet-500"
        />
      </Field>

      <Field label="Collection">
        <select
          aria-label="Collection"
          aria-busy={status === "loading"}
          disabled={status !== "ready"}
          value={status === "ready" ? (data.collection_name as string) || "" : ""}
          onChange={(e) => handleCollectionChange(e.target.value)}
          className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded text-sm text-zinc-200 focus:outline-none focus:ring-1 focus:ring-violet-500 disabled:cursor-not-allowed disabled:text-zinc-400"
        >
          <option value="">{collectionPlaceholder[status]}</option>
          {collections.map((c) => (
            <option key={c.id || c.name} value={c.name}>
              {c.name}
            </option>
          ))}
        </select>
      </Field>

      <Field label={`Results to Retrieve: ${data.n_results ?? 5}`}>
        <input
          type="range"
          min={1}
          max={20}
          step={1}
          value={(data.n_results as number) ?? 5}
          onChange={(e) =>
            updateNodeData(nodeId, { n_results: parseInt(e.target.value) })
          }
          className="w-full accent-blue-500"
        />
      </Field>
    </div>
  );
}

function Field({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div>
      <label className="block text-xs font-medium text-zinc-400 mb-1.5">
        {label}
      </label>
      {children}
    </div>
  );
}
