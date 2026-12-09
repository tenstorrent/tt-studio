// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Typography } from "@tenstorrent/vesper/typography";
import { ModelPicker } from "@/src/vesper/components/model-picker";
import { useHealthyModels } from "@/src/vesper/hooks/use-healthy-models";
import { DocumentsPanel } from "./components/documents-panel";

export default function EmbeddingPage() {
  const { models, isLoading, selected, setSelectedId } =
    useHealthyModels("embedding");
  // A Chroma collection is locked to one embedding function for life, so it has
  // to key on the model's stable identity, not this ephemeral deploy/container id.
  const modelIdentifier = selected?.hfModelId || selected?.modelName;

  return (
    <div className="min-h-full flex items-start justify-center p-vesper-10 text-left">
      <section className="w-full max-w-3xl flex flex-col gap-vesper-8 p-vesper-6 rounded-vesper-4 border border-vesper-border-secondary bg-vesper-background-primary">
        <header className="flex flex-col gap-vesper-2 text-center">
          <Typography
            as="h2"
            variant="heading-md"
            className="text-vesper-text-primary"
          >
            Embeddings
          </Typography>
          <Typography variant="copy-md" className="text-vesper-text-secondary">
            Upload and search documents using a deployed embedding model
          </Typography>
        </header>

        <ModelPicker
          label="Embedding model"
          models={models}
          isLoading={isLoading}
          value={selected?.id ?? null}
          onChange={setSelectedId}
          emptyText="No embedding model is ready."
        />

        {/* upload, browse, and search a document collection */}
        {modelIdentifier && (
          <DocumentsPanel modelIdentifier={modelIdentifier} />
        )}
      </section>
    </div>
  );
}
