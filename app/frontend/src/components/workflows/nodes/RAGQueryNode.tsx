// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2027 Tenstorrent AI ULC

import { memo, useEffect } from "react";
import { AlertTriangle, Database } from "lucide-react";
import type { NodeProps } from "@xyflow/react";
import { useRAGCollections } from "../useRAGCollections";
import BaseNode from "./BaseNode";
import { useWorkflowStore } from "../../../store/workflowStore";

function RAGQueryNodeComponent({ id, data }: NodeProps) {
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData);

  const label = (data.label as string) || "RAG Query";
  const collection = data.collection_name as string | undefined;

  const { collections, status } = useRAGCollections(!collection);

  // The node owns auto-selection even when the config panel is open.
  useEffect(() => {
    if (status !== "ready" || collection || data._autoSelectAttempted) {
      return;
    }

    const first = collections[0].name;
    updateNodeData(id, {
      collection_name: first,
      _autoSelectedCollection: first,
      _autoSelectAttempted: true,
    });
  }, [status, collections, collection, data._autoSelectAttempted, id, updateNodeData]);

  return (
    <BaseNode
      id={id}
      label={label}
      icon={<Database className="w-4 h-4" />}
      accent="#60a5fa"
    >
      {collection ? (
        <p className="text-[11px] text-zinc-500 truncate" title={collection}>
          <span className="text-zinc-600">Collection:</span> {collection}
        </p>
      ) : status === "empty" ? (
        <div className="mb-1 text-xs text-yellow-200">
          <p className="flex items-center gap-1">
            <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
            No collections available
          </p>
        </div>
      ) : status === "error" ? (
        <p className="text-xs text-red-300">Unable to load collections</p>
      ) : (
        <p className="text-xs text-zinc-400">
          {status === "loading" ? "Loading collections…" : "Select a collection in node settings"}
        </p>
      )}
      <p className="text-[11px] text-zinc-500">
        <span className="text-zinc-600">Top-k:</span> {(data.n_results as number) ?? 5}
      </p>
    </BaseNode>
  );
}

export default memo(RAGQueryNodeComponent);
