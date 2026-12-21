// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useState } from "react";
import { Button } from "@tenstorrent/vesper/button";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import { Document, Search, Spinner, Trash } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { Select } from "@tenstorrent/vesper/select";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  createCollection,
  deleteCollection,
  fetchCollections,
  fetchDocuments,
  queryCollection,
  uploadDocument,
  type CollectionQueryResult,
} from "@/src/components/rag";
import type { RagDataSource } from "@/src/components/chatui/types";
import { getErrorMessage } from "@/src/utils/errors";
import { collectionNameForFile } from "@/src/vesper/pages/knowledge-base/hooks";
import { SearchResults } from "./search-results";
import { UploadArea, type UploadItem } from "./upload-area";

/** Selecting this in the collection picker creates one from the next upload. */
const NEW_COLLECTION = "__new__";

interface DocumentsPanelProps {
  /** hf_model_id (preferred) or model_name of the currently-selected embedding
   * model -- the stable identity a collection is locked to (see the page). */
  modelIdentifier: string;
}

interface DocEntry {
  filename: string;
  chunks_count: number;
  upload_date?: string;
}

export function DocumentsPanel({ modelIdentifier }: DocumentsPanelProps) {
  const embedFuncName = `tt-embed:${modelIdentifier}`;

  const [collections, setCollections] = useState<RagDataSource[]>([]);
  const [selectedCollection, setSelectedCollection] = useState("");
  const [loadingCollections, setLoadingCollections] = useState(true);
  const [documents, setDocuments] = useState<DocEntry[]>([]);
  const [uploadFiles, setUploadFiles] = useState<UploadItem[]>([]);
  const [queryText, setQueryText] = useState("");
  const [queryResults, setQueryResults] =
    useState<CollectionQueryResult | null>(null);
  const [isQuerying, setIsQuerying] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);

  const loadCollections = useCallback(async () => {
    try {
      const all: RagDataSource[] = await fetchCollections();
      const matching = all.filter(
        (c) => c.metadata?.embedding_func_name === embedFuncName
      );
      setCollections(matching);
      return matching;
    } catch {
      addToast({
        variant: "danger",
        content: "Failed to load collections for this model",
      });
      return [];
    } finally {
      setLoadingCollections(false);
    }
  }, [embedFuncName]);

  // Model switched: this panel's collection list is model-scoped, so reset.
  useEffect(() => {
    setSelectedCollection("");
    setDocuments([]);
    setQueryResults(null);
    setLoadingCollections(true);
    loadCollections();
  }, [loadCollections]);

  useEffect(() => {
    if (!selectedCollection) {
      setDocuments([]);
      return;
    }
    fetchDocuments(selectedCollection)
      .then((d) => setDocuments(d.documents || []))
      .catch(() => setDocuments([]));
  }, [selectedCollection]);

  const patchUpload = (id: string, patch: Partial<UploadItem>) =>
    setUploadFiles((prev) =>
      prev.map((u) => (u.id === id ? { ...u, ...patch } : u))
    );

  const handleFilesSelected = async (files: File[]) => {
    for (const file of files) {
      const uploadId = `${file.name}-${Date.now()}-${Math.random()}`;
      setUploadFiles((prev) => [
        ...prev,
        {
          id: uploadId,
          file,
          status: "loading",
          progress: 20,
          statusText: "Uploading…",
        },
      ]);

      try {
        let targetCollection = selectedCollection;
        if (!targetCollection) {
          targetCollection = collectionNameForFile(file.name);
          patchUpload(uploadId, {
            statusText: `Creating collection "${targetCollection}"…`,
          });
          await createCollection({
            collectionName: targetCollection,
            ttEmbeddingModel: modelIdentifier,
          });
          setSelectedCollection(targetCollection);
        }

        patchUpload(uploadId, {
          progress: 60,
          statusText: "Chunking & generating embeddings…",
        });
        await uploadDocument({ file, collectionName: targetCollection });

        patchUpload(uploadId, {
          status: "success",
          progress: 100,
          statusText: "Embedded",
        });

        await loadCollections();
        const docs = await fetchDocuments(targetCollection);
        setDocuments(docs.documents || []);
      } catch (err) {
        patchUpload(uploadId, {
          status: "error",
          errorMessage: err instanceof Error ? err.message : "Upload failed",
        });
      }
    }
  };

  const handleQuery = async () => {
    if (!selectedCollection || !queryText.trim()) return;
    setIsQuerying(true);
    setQueryResults(null);
    try {
      const result = await queryCollection(
        selectedCollection,
        queryText.trim()
      );
      setQueryResults(result);
    } catch (err) {
      addToast({
        variant: "danger",
        content: `Search failed: ${getErrorMessage(err)}`,
      });
    } finally {
      setIsQuerying(false);
    }
  };

  const handleDeleteCollection = async () => {
    if (!selectedCollection) return;
    setIsDeleting(true);
    try {
      await deleteCollection({ collectionName: selectedCollection });
      addToast({
        variant: "success",
        content: `Deleted collection "${selectedCollection}"`,
        timeout: 4000,
      });
      setSelectedCollection("");
      setQueryResults(null);
      setConfirmingDelete(false);
      await loadCollections();
    } catch (err) {
      addToast({
        variant: "danger",
        content: `Failed to delete collection: ${getErrorMessage(err)}`,
      });
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <div className="flex flex-col gap-vesper-8">
      <div className="flex flex-col gap-vesper-2">
        <Typography
          as="span"
          variant="label-sm"
          className="text-vesper-text-secondary"
        >
          Collection
        </Typography>
        <div className="flex items-center gap-vesper-3">
          <div className="flex-1 min-w-0 flex flex-col">
            <Select
              size="lg"
              aria-label="Collection"
              placeholder="Select a collection"
              disabled={loadingCollections}
              options={[
                {
                  value: NEW_COLLECTION,
                  label: "+ New collection (named from first upload)",
                },
                ...collections.map((c) => ({ value: c.name, label: c.name })),
              ]}
              value={selectedCollection || NEW_COLLECTION}
              onValueChange={(v) =>
                setSelectedCollection(!v || v === NEW_COLLECTION ? "" : v)
              }
            />
          </div>
          {selectedCollection && (
            <IconButton
              type="button"
              size="lg"
              variant="subtle"
              icon={<Trash />}
              aria-label="Delete this collection"
              disabled={isDeleting}
              onClick={() => setConfirmingDelete(true)}
            />
          )}
        </div>
        <Typography variant="copy-xs" className="text-vesper-text-tertiary">
          Locked to this model's vector space: only collections created with it
          appear here.
        </Typography>
      </div>

      <UploadArea
        items={uploadFiles}
        onFiles={(files) => void handleFilesSelected(files)}
        onRemove={(id) =>
          setUploadFiles((prev) => prev.filter((u) => u.id !== id))
        }
      />

      {selectedCollection && documents.length > 0 && (
        <div className="flex flex-col gap-vesper-2">
          <Typography
            as="span"
            variant="label-sm"
            className="text-vesper-text-secondary"
          >
            Documents in "{selectedCollection}"
          </Typography>
          <ul className="flex flex-col max-h-48 overflow-auto rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-secondary">
            {documents.map((doc) => (
              <li
                key={doc.filename}
                className="flex items-center gap-vesper-3 px-vesper-4 py-vesper-3 border-b border-vesper-border-secondary last:border-b-0"
              >
                <Document
                  className="w-4 h-4 shrink-0 text-vesper-icon-tertiary"
                  aria-hidden
                />
                <Typography
                  as="span"
                  variant="copy-sm"
                  className="flex-1 min-w-0 truncate text-vesper-text-primary"
                >
                  {doc.filename}
                </Typography>
                <Typography
                  as="span"
                  variant="copy-xs"
                  className="shrink-0 text-vesper-text-tertiary"
                >
                  {doc.chunks_count} chunk{doc.chunks_count === 1 ? "" : "s"}
                </Typography>
              </li>
            ))}
          </ul>
        </div>
      )}

      {selectedCollection && (
        <div className="flex flex-col gap-vesper-3">
          <Typography
            as="span"
            variant="label-sm"
            className="text-vesper-text-secondary"
          >
            Search this collection
          </Typography>
          <form
            className="flex items-center gap-vesper-3"
            onSubmit={(e) => {
              e.preventDefault();
              void handleQuery();
            }}
          >
            <div className="flex-1 min-w-0">
              <TextInput
                size="lg"
                aria-label="Search query"
                placeholder="Ask something about the uploaded documents…"
                value={queryText}
                disabled={isQuerying}
                onChange={(e) => setQueryText(e.target.value)}
              />
            </div>
            <Button
              type="submit"
              size="lg"
              disabled={isQuerying || !queryText.trim()}
              iconLeft={
                isQuerying ? <Spinner className="animate-spin" /> : <Search />
              }
            >
              Search
            </Button>
          </form>
          {queryResults && <SearchResults results={queryResults} />}
        </div>
      )}

      <Modal
        open={confirmingDelete}
        onOpenChange={(open) => {
          if (!open && !isDeleting) setConfirmingDelete(false);
        }}
        title="Delete collection?"
        description={`"${selectedCollection}" and every document in it will be removed.`}
        width={480}
        dismissible={!isDeleting}
        className="text-left"
      >
        <div className="flex justify-end gap-vesper-6">
          <Button
            size="lg"
            variant="tertiary"
            disabled={isDeleting}
            onClick={() => setConfirmingDelete(false)}
          >
            Cancel
          </Button>
          <Button
            size="lg"
            variant="danger"
            disabled={isDeleting}
            onClick={() => void handleDeleteCollection()}
          >
            {isDeleting ? "Deleting" : "Delete"}
          </Button>
        </div>
      </Modal>
    </div>
  );
}
