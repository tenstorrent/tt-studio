// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useRef, useState } from "react";
import { addToast } from "@tenstorrent/vesper/toast";
import { ModelToolbar } from "@/src/vesper/components/model-toolbar";
import { PromptComposer } from "@/src/vesper/components/prompt-composer";
import { useHealthyModels } from "@/src/vesper/hooks/use-healthy-models";
import { Examples } from "./components/examples";
import { GenerationList } from "./components/generation-list";
import { useVideoGeneration } from "./use-video-generation";

export default function VideoGenerationPage() {
  const { models, isLoading, selected, setSelectedId } =
    useHealthyModels("video_generation");
  const { generations, progress, isGenerating, generate, clear } =
    useVideoGeneration(selected?.id ?? "");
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
        emptyText="No video generation model is ready."
      />

      {generations.length === 0 ? (
        <Examples
          modelName={selected?.modelName ?? null}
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
          progress={progress}
          canClear={!isGenerating}
          onClear={clear}
        />
      )}

      <PromptComposer
        value={prompt}
        onChange={setPrompt}
        onSubmit={submit}
        label="Video prompt"
        placeholder="Describe the video you want to generate…"
        actionLabel="Generate video"
        busyLabel="Generating video"
        busy={isGenerating}
        modelReady={!!selected}
        textAreaRef={textAreaRef}
      />
    </div>
  );
}
