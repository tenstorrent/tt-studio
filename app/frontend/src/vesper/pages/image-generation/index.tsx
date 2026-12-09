// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useRef, useState } from "react";
import { addToast } from "@tenstorrent/vesper/toast";
import { ModelToolbar } from "@/src/vesper/components/model-toolbar";
import { PromptComposer } from "@/src/vesper/components/prompt-composer";
import { useHealthyModels } from "@/src/vesper/hooks/use-healthy-models";
import { GenerationList } from "./components/generation-list";
import { Showcase } from "./components/showcase";
import { useImageGeneration } from "./use-image-generation";

// Deployed mode routes to the cloud endpoint and needs no local model.
const isCloud = import.meta.env.VITE_ENABLE_DEPLOYED === "true";

export default function ImageGenerationPage() {
  const { models, isLoading, selected, setSelectedId } =
    useHealthyModels("image_generation");
  const { generations, isGenerating, generate, clear } = useImageGeneration(
    selected?.id ?? ""
  );
  const [prompt, setPrompt] = useState("");
  const textAreaRef = useRef<HTMLTextAreaElement | null>(null);

  const submit = () => {
    void generate(prompt);
    setPrompt("");
  };

  return (
    <div className="h-full flex flex-col text-left">
      <ModelToolbar
        models={models}
        isLoading={isLoading}
        value={selected?.id ?? null}
        onChange={setSelectedId}
        emptyText="No image generation model is ready."
      />

      {generations.length === 0 ? (
        <Showcase
          onPick={(example) => {
            setPrompt(example);
            textAreaRef.current?.focus();
            addToast({
              variant: "success",
              content: "Prompt loaded into the input area",
              timeout: 3000,
            });
          }}
        />
      ) : (
        <GenerationList
          generations={generations}
          canClear={!isGenerating}
          onClear={clear}
        />
      )}

      <PromptComposer
        value={prompt}
        onChange={setPrompt}
        onSubmit={submit}
        label="Image prompt"
        placeholder="Describe the image you want to generate…"
        actionLabel="Generate image"
        busyLabel="Generating image"
        busy={isGenerating}
        modelReady={isCloud || !!selected}
        textAreaRef={textAreaRef}
      />
    </div>
  );
}
