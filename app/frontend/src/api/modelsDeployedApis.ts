// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";
import { customToast } from "../components/CustomToaster";
import { NavigateFunction } from "react-router-dom";
import { type Model } from "../contexts/ModelsContext";
import { type HealthStatus } from "../types/models";

const dockerAPIURL = "/docker-api/";
const modelAPIURL = "/models-api/";
const statusURl = `${dockerAPIURL}status/`;
const deployedModelsURL = `${modelAPIURL}deployed/`;
const deploymentsURL = `${dockerAPIURL}deployments/`;

interface PortBinding {
  HostIp: string;
  HostPort: string;
}

interface Network {
  DNSNames: string[];
}

interface ContainerData {
  name: string;
  status: string;
  health: string;
  create: string;
  image_id: string;
  image_name: string;
  port_bindings: { [key: string]: PortBinding[] };
  networks: { [key: string]: Network };
  device_id?: number | null;
  device_ids?: number[];
  /** Set when status is enriched from deploy cache; used for navbar routing. */
  model_type?: string;
}

export interface DeployedModelInfo {
  id: string;
  modelName: string;
  status: string;
  model_type?: string;
  internal_url?: string;
  health_url?: string;
  max_model_len?: number | null;
  tool_calling_enabled?: boolean;
  /** True when the model's thinking mode can be switched per request. */
  thinking_toggle?: boolean;
  /** Set when deployed with merged fine-tuned (LoRA) weights; enables completion/template testing mode in chat. */
  host_weights_dir?: string | null;
  model_impl?: {
    model_name?: string;
    hf_model_id?: string;
    model_type?: string;
    param_count?: number | null;
  };
}

export const ModelType = {
  ChatModel: "ChatModel",
  VLM: "VLM",
  ImageGeneration: "ImageGeneration",
  VideoGeneration: "VideoGeneration",
  ObjectDetectionModel: "ObjectDetectionModel",
  SpeechRecognitionModel: "SpeechRecognitionModel",
  FaceRecognitionModel: "FaceRecognitionModel",
  TTS: "TTS",
  Embedding: "Embedding",
  CNN: "CNN",
  Training: "Training",
  /** Registered container whose model could not be identified: status only, no interaction page. */
  Unknown: "Unknown",
};

/**
 * Model types TT Studio has no interaction page for. An unidentified container
 * has no known request shape — offering a Chat page or the chat-shaped API
 * page for it would only lead somewhere that cannot work. Such models still
 * show their status and keep Logs/Delete.
 */
const MODEL_TYPES_WITHOUT_UI: string[] = [ModelType.Unknown];

export const hasInteractionPage = (frontendModelType: string): boolean =>
  !MODEL_TYPES_WITHOUT_UI.includes(frontendModelType);

/**
 * Map backend model_type strings (from catalog/API) to frontend ModelType constants.
 * Normalizes casing so values like SPEECH_RECOGNITION still map correctly.
 * Falls back to ChatModel for unknown types.
 */
export const getModelTypeFromBackendType = (backendType: string): string => {
  const normalized = String(backendType ?? "").toLowerCase();
  switch (normalized) {
    case "chat":
      return ModelType.ChatModel;
    case "vlm":
      return ModelType.VLM;
    case "image_generation":
      return ModelType.ImageGeneration;
    case "video_generation":
      return ModelType.VideoGeneration;
    case "object_detection":
      return ModelType.ObjectDetectionModel;
    case "speech_recognition":
      return ModelType.SpeechRecognitionModel;
    case "face_recognition":
      return ModelType.FaceRecognitionModel;
    case "tts":
      return ModelType.TTS;
    case "embedding":
      return ModelType.Embedding;
    case "cnn":
      return ModelType.CNN;
    case "training":
      return ModelType.Training;
    case "unknown":
      return ModelType.Unknown;
    default:
      return ModelType.ChatModel;
  }
};

/**
 * One canonical row per deployed-or-pending model, returned by
 * /docker-api/deployments/. This is the SoT view backed by deployment_store
 * reconciled against live Docker. Every UI surface should prefer this over fetchModels()/fetchDeployedModelsInfo(), which remain as thin shims.
 */
export interface CanonicalDeployment {
  id: string; // Docker container_id (or "pending-<deployment_id>" during placeholder window).
  name: string;
  status: string;
  health: string;
  image_name: string | null;
  image_id: string | null;
  port_bindings: { [key: string]: PortBinding[] | null };
  networks: { [key: string]: Network };
  device_id: number | null;
  device_ids: number[] | null;
  model_type: string | null;  // Top-level echo of model_impl.model_type.value for navbar routing.
  coding_agent_eligible?: boolean;  // Backend SSOT: usable via the coding-agent gateway.
  model_impl: {
    model_name?: string;
    hf_model_id?: string;
    model_type?: string;
    param_count?: number | null;
    [key: string]: unknown;
  } | null;
  internal_url: string | null;
  health_url: string | null;
  source: "managed" | "docker_only";
  is_pending: boolean;
  deployed_at: string | null;
  stopped_by_user: boolean;
  deployment_id?: number;
  deployment_model_name?: string;
  /**
   * Set when the backend could not reach docker-control-service and served this
   * entry from its last known good state. The model itself is unaffected —
   * inference and the readiness probe go straight to the container — but
   * container management (deploy/stop/logs) is unavailable until it recovers.
   */
  status_stale?: boolean;
}

// Fetch the current deployed models from the canonical endpoint, which is the single source of truth for current deployed models.
export const fetchDeployments = async (): Promise<CanonicalDeployment[]> => {
  const response = await axios.get<{ [containerId: string]: Omit<CanonicalDeployment, "id"> }>(
    deploymentsURL,
    {
      timeout: 10000,
      headers: { "Cache-Control": "no-cache" },
    },
  );
  const data = response.data || {};
  return Object.entries(data).map(([id, entry]) => ({ id, ...entry }));
};

/** Format Docker port_bindings into the "host:port->container/proto" string the UI expects. */
function formatPortBindings(bindings: CanonicalDeployment["port_bindings"]): string {
  if (!bindings || Object.keys(bindings).length === 0) return "No ports";
  return Object.keys(bindings)
    .map((containerPort) => {
      const bindList = bindings[containerPort];
      if (!bindList || bindList.length === 0) return `${containerPort} (unbound)`;
      const b = bindList[0];
      return `${b.HostIp}:${b.HostPort}->${containerPort}`;
    })
    .join(", ");
}


// A deployment is "deployed" (visible in the models list) when it is a managed, non-pending deployment.
export function isVisibleDeployment(d: CanonicalDeployment): boolean {
  return d.source === "managed" && !d.is_pending;
}

export function canonicalToModel(d: CanonicalDeployment): Model {
  // A managed deployment whose container has fallen off tt_studio_network is a
  // stray — it can't be reached, so flag it for the UI to surface a reconnect path.
  const onTtNetwork = Object.keys(d.networks ?? {}).some((n) => n.includes("tt_studio"));
  return {
    id: d.id,
    name: d.deployment_model_name ?? d.model_impl?.model_name ?? d.name ?? "Unnamed",
    image: d.image_name ?? "Unknown image",
    status: d.status ?? "unknown",
    health: (typeof d.health === "string" ? d.health : "") || "unknown",
    ports: formatPortBindings(d.port_bindings),
    device_id: d.device_id ?? null,
    device_ids: d.device_ids ?? undefined,
    model_type: d.model_type ?? undefined,
    coding_agent_eligible: d.coding_agent_eligible ?? false,
    disconnected: d.source === "managed" && !onTtNetwork,
  };
}

// Probe a single deployment's real readiness via the same endpoint HealthBadge
// uses. 200 = ready to serve, 202 = still warming up, 503 = unavailable. This is
// the authoritative "usable" signal; the deployments `health` field only carries
// Docker's raw container health, which is not a readiness signal.
export const fetchModelHealth = async (
  deployId: string,
): Promise<HealthStatus> => {
  try {
    const response = await fetch(`${modelAPIURL}health/?deploy_id=${deployId}`);
    if (response.status === 200) return "healthy";
    if (response.status === 202) return "starting";
    if (response.status === 503) return "unavailable";
    return "unknown";
  } catch {
    return "unknown";
  }
};

export const fetchModels = async (): Promise<Model[]> => {
  try {
    console.log(`Fetching models from ${statusURl}`);
    const response = await axios.get<{ [key: string]: ContainerData }>(
      statusURl,
      {
        timeout: 10000, // 10 second timeout
        headers: { "Cache-Control": "no-cache" },
      }
    );

    if (!response.data) {
      console.error("Received empty response data");
      throw new Error("Empty response from server");
    }

    const data = response.data;
    console.log("Raw response data:", data);

    if (Object.keys(data).length === 0) {
      console.log("No containers found in response");
      return [];
    }

    const models: Model[] = Object.keys(data).map((key) => {
      const container = data[key];

      // Handle possible null port_bindings
      let portMapping = "No ports";
      if (
        container.port_bindings &&
        Object.keys(container.port_bindings).length > 0
      ) {
        portMapping = Object.keys(container.port_bindings)
          .filter((port) => container.port_bindings[port] !== null)
          .map((port) => {
            if (!container.port_bindings[port]) {
              return `${port} (unbound)`;
            }
            return `${container.port_bindings[port][0].HostIp}:${container.port_bindings[port][0].HostPort}->${port}`;
          })
          .join(", ");
      }

      return {
        id: key,
        image: container.image_name || "Unknown image",
        status: container.status || "unknown",
        health: (typeof container.health === "string" ? container.health : "") || "unknown",
        ports: portMapping,
        name: container.name || "Unnamed container",
        device_id: container.device_id ?? null,
        device_ids: container.device_ids ?? undefined,
        model_type: container.model_type,
      };
    });

    console.log("Processed models:", models);
    return models;
  } catch (error) {
    console.error("Error fetching models:", error);
    if (axios.isAxiosError(error)) {
      if (error.code === "ECONNABORTED") {
        customToast.error("Request timeout: Server took too long to respond");
      } else if (error.response) {
        customToast.error(
          `Server error: ${error.response.status} ${error.response.statusText}`
        );
      } else if (error.request) {
        customToast.error("Network error: No response received from server");
      } else {
        customToast.error(`Request error: ${error.message}`);
      }
    } else {
      customToast.error(
        `Failed to fetch models: ${error instanceof Error ? error.message : "Unknown error"}`
      );
    }
    throw error;
  }
};

export interface SSEResult {
  status: string;
  output: string;
  message: string;
}

/**
 * Consume a backend SSE stream until its `complete` event.
 * Calls onLog per `log` line and onStep per `step` change; resolves with the
 * final status and full output. Rejects on connection loss or if the whole stream exceeds STREAM_TIMEOUT_MS.
 */
const STREAM_TIMEOUT_MS = 300_000; // 5 min — comfortably above the worst-case reset

export const consumeSSE = (
  url: string,
  onLog?: (line: string) => void,
  // deviceIds: the devices a reset step covers, when the backend says
  onStep?: (step: string, deviceIds?: number[]) => void,
): Promise<SSEResult> =>
  new Promise((resolve, reject) => {
    const es = new EventSource(url, { withCredentials: true });
    let output = "";
    const timer = window.setTimeout(() => {
      es.close();
      reject(new Error("Stream timed out — the backend may still be processing."));
    }, STREAM_TIMEOUT_MS);
    const done = (fn: () => void) => {
      window.clearTimeout(timer);
      es.close();
      fn();
    };

    es.onmessage = (event) => {
      let data: {
        type?: string;
        step?: string;
        status?: string;
        message?: string;
        device_ids?: unknown;
      };
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }
      if (data.type === "step" && data.step) {
        onStep?.(
          data.step,
          Array.isArray(data.device_ids)
            ? data.device_ids.map(Number).filter(Number.isFinite)
            : undefined,
        );
      } else if (data.type === "log" && data.message) {
        output += `${data.message}\n`;
        onLog?.(data.message);
      } else if (data.type === "complete") {
        done(() =>
          resolve({ status: data.status ?? "error", output, message: data.message ?? "" }),
        );
      }
    };

    es.onerror = () => done(() => reject(new Error("Connection to stream lost.")));
  });

/** Stream a board/device reset (`tt-smi -r`), forwarding log lines to onLog. */
export const streamResetAction = consumeSSE;

/**
 * Stop (and optionally reset) a model via the streaming stop endpoint.
 * Resolves once the stream completes; throws if the stop did not succeed.
 */
export const deleteModel = async (
  modelId: string,
  skipDeviceReset: boolean = false,
): Promise<void> => {
  const url = `${dockerAPIURL}stop/stream/${modelId}/?skip_device_reset=${skipDeviceReset}`;
  const { status, message } = await consumeSSE(url);
  if (status !== "success") {
    throw new Error(message || "Failed to stop the container");
  }
};

/** Progress snapshot for a whole-board "Reset All" background job. */
export interface ResetAllStatus {
  step: string; // "idle" | "deleting" | "resetting" | "done"
  logs: string[];
  done: boolean;
  ok: boolean;
  error: string | null;
  deleted: string[];
  remaining: string[];
  /** When the job last wrote progress (absent while no job has run) */
  updated_at?: string;
}

/**
 * Start a whole-board reset (stop all models, then reset the board) as a backend
 * background job. Returns immediately; poll getResetAllStatus() for progress.
 * Plain request/response — no EventSource, so it cannot fail with
 * "Connection to stream lost."
 */
export const startResetAll = async (): Promise<void> => {
  await axios.post(`${dockerAPIURL}reset_all/`);
};

/** Read the current whole-board reset progress. */
export const getResetAllStatus = async (): Promise<ResetAllStatus> => {
  const { data } = await axios.get<ResetAllStatus>(`${dockerAPIURL}reset_all/status/`);
  return data;
};

export const handleRedeploy = (modelName: string): void => {
  customToast.success(`Model ${modelName} has been redeployed.`);
};

export const handleModelNavigationClick = (
  modelID: string,
  modelName: string,
  navigate: NavigateFunction,
  modelType?: string
): void => {
  const resolvedModelType = modelType ?? getModelTypeFromName(modelName);
  const destination = getDestinationFromModelType(
    resolvedModelType,
    modelName
  );
  console.log(`${resolvedModelType} button clicked for model: ${modelID}`);
  console.log(`Opening ${resolvedModelType} for model: ${modelName}`);
  customToast.success(`${destination.slice(1)} page opened!`);

  navigate(destination, {
    state: { containerID: modelID, modelName: modelName },
  });

  console.log(`Navigated to ${destination} page`);
};

/**
 * Model families that read text off images and answer on /v1/chat/completions.
 *
 * Deliberately family names rather than a bare "ocr" substring: the OCR page
 * sends a fixed transcription instruction ("OCR:") that is specific to these
 * models, so matching any VLM that merely has "ocr" in its name would send it
 * a prompt it was never trained on and produce plausible-looking nonsense with
 * nothing on screen to explain it. Adding a new family is a one-line change.
 */
const OCR_MODEL_PATTERNS = [
  "paddleocr",
  "got-ocr",
  "dots.ocr",
  "dots-ocr",
  "olmocr",
  "nanonets-ocr",
  "ocrflux",
];

/** True for a VLM that belongs on the OCR page rather than the chat page. */
export const isOcrCapableModel = (
  modelName?: string,
  image?: string
): boolean => {
  const combined = `${modelName ?? ""} ${image ?? ""}`.toLowerCase();
  return OCR_MODEL_PATTERNS.some((pattern) => combined.includes(pattern));
};

export const getDestinationFromModelType = (
  modelType: string,
  modelName?: string,
  image?: string
): string => {
  switch (modelType) {
    case ModelType.ChatModel:
      return "/chat";
    case ModelType.VLM:
      // Most VLMs reuse the chat UI (it supports image content); the OCR
      // families get the purpose-built drop-photos-get-text page instead.
      return isOcrCapableModel(modelName, image) ? "/ocr" : "/chat";
    case ModelType.ImageGeneration:
      return "/image-generation";
    case ModelType.VideoGeneration:
      return "/video-generation";
    case ModelType.ObjectDetectionModel:
      return "/object-detection";
    case ModelType.SpeechRecognitionModel:
      return "/speech-to-text";
    case ModelType.FaceRecognitionModel:
      return "/face-recognition";
    case ModelType.TTS:
      return "/tts";
    case ModelType.Embedding:
      return "/embedding";
    case ModelType.CNN:
      return "/object-detection"; // CNN reuses object detection UI
    case ModelType.Training:
      return "/training";
    default:
      return "/chat";
  }
};

// ----- deployModel with device_id support -----
export const deployModel = async (
  modelId: string,
  weightsId: string,
  deviceId: number = 0,
): Promise<{ job_id?: string; status?: string; message?: string }> => {
  const payload = JSON.stringify({
    model_id: modelId,
    weights_id: weightsId,
    device_id: deviceId,
  });
  const response = await fetch("/docker-api/deploy/", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: payload,
  });
  return response.json();
};

// Cancel an in-flight deployment (during image pull or weight download). Stops the
// download and frees the reserved board; partial weight files are kept for resume.
export const cancelDeployment = async (
  jobId: string,
): Promise<{ status?: string; job_id?: string; stopped_records?: number }> => {
  const response = await fetch(`/docker-api/deploy/cancel/${jobId}/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
  return response.json();
};

// ----- TTS Inference -----
export const runTTSInference = async (
  deployId: string,
  text: string,
): Promise<Blob> => {
  const response = await fetch("/models-api/tts/", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ deploy_id: deployId, text }),
  });
  if (!response.ok) {
    throw new Error(`TTS request failed: HTTP ${response.status}`);
  }
  return response.blob();
};

// ----- Embedding Inference -----
export interface EmbeddingResult {
  embedding: number[];
  model: string;
}

export interface DeployedEmbeddingModel {
  id: string;
  modelName: string;
  /** The HF org/repo id, when known -- the stable identity a Chroma collection
   * locks itself to (see EmbeddingDemo / RagManagement's embedding picker). */
  hfModelId?: string;
}

/** Shared shape for every "pick which deployed model to use" dropdown
 * (EmbeddingDemo, TTSDemo, Chat's model selector, Speech to Text). */
export type DeployedModelSummary = DeployedEmbeddingModel;

/** Deployed models of the given backend model_type(s), filtered to only ones
 * that have actually finished warming up. A model still deploying/starting is
 * a running container that fetchModelHealth (the same live probe the navbar
 * uses to gate its own nav entries) has not yet reported "healthy" for --
 * listing it here would let a user pick a model that can't serve a request
 * yet. Type matching is case-insensitive: backend endpoints don't agree on
 * casing for model_type ("embedding" vs "EMBEDDING"). */
export const fetchHealthyModelsByType = async (
  modelType: string | string[]
): Promise<DeployedModelSummary[]> => {
  const wanted = (Array.isArray(modelType) ? modelType : [modelType]).map((t) =>
    t.toLowerCase()
  );
  try {
    const res = await fetch("/models-api/deployed/");
    if (!res.ok) return [];
    const data = await res.json();
    const candidates = Object.entries(data)
      .map(([id, info]: [string, any]) => ({
        id,
        modelName:
          info.model_impl?.model_name ||
          info.model_impl?.hf_model_id ||
          "Unknown",
        hfModelId: info.model_impl?.hf_model_id,
        model_type: String(info.model_impl?.model_type ?? "").toLowerCase(),
      }))
      .filter((m) => wanted.includes(m.model_type));
    const healthResults = await Promise.all(
      candidates.map((m) => fetchModelHealth(m.id))
    );
    return candidates
      .filter((_, i) => healthResults[i] === "healthy")
      .map(({ id, modelName, hfModelId }) => ({ id, modelName, hfModelId }));
  } catch {
    return [];
  }
};

/** Currently deployed, healthy embedding models, for any UI that lets the
 * user pick one to back a Chroma collection with (EmbeddingDemo's Documents
 * tab, RAG upload). */
export const fetchEmbeddingModels = async (): Promise<DeployedEmbeddingModel[]> =>
  fetchHealthyModelsByType("embedding");

/** Currently deployed, healthy speech-recognition models, for the marketplace
 * apps' companion STT picker. */
export const fetchSttModels = async (): Promise<DeployedModelSummary[]> =>
  fetchHealthyModelsByType("speech_recognition");

/** Currently deployed, healthy TTS models, for the marketplace apps'
 * companion TTS picker. */
export const fetchTtsModels = async (): Promise<DeployedModelSummary[]> =>
  fetchHealthyModelsByType("tts");

/** Currently deployed, healthy image-generation models, for the marketplace
 * apps' companion image picker. */
export const fetchImageModels = async (): Promise<DeployedModelSummary[]> =>
  fetchHealthyModelsByType("image_generation");

export const runEmbeddingInference = async (
  deployId: string,
  input: string,
): Promise<EmbeddingResult> => {
  const response = await fetch("/models-api/embedding/", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ deploy_id: deployId, input }),
  });
  if (!response.ok) {
    const errorText = await response.text();
    throw new Error(`Embedding request failed: HTTP ${response.status} ${errorText}`);
  }
  const data = await response.json();
  return { embedding: data.data?.[0]?.embedding ?? [], model: data.model };
};

// ----- Voice Pipeline -----
export interface VoicePipelineRequest {
  audioFile: File;
  whisperDeployId: string;
  llmDeployId: string;
  ttsDeployId?: string;
  systemPrompt?: string;
}

/**
 * Calls the voice pipeline endpoint and returns an SSE EventSource.
 * The caller is responsible for closing the EventSource when done.
 */
export const runVoicePipeline = async (
  req: VoicePipelineRequest,
  onTranscript: (text: string) => void,
  onLlmChunk: (text: string) => void,
  onAudio: (dataUrl: string) => void,
  onError: (stage: string, message: string) => void,
  onDone: () => void,
  onMetrics?: (metrics: Record<string, number>) => void,
): Promise<void> => {
  const form = new FormData();
  form.append("audio_file", req.audioFile);
  form.append("whisper_deploy_id", req.whisperDeployId);
  form.append("llm_deploy_id", req.llmDeployId);
  if (req.ttsDeployId) form.append("tts_deploy_id", req.ttsDeployId);
  if (req.systemPrompt) form.append("system_prompt", req.systemPrompt);

  const response = await fetch("/models-api/pipeline/voice/", {
    method: "POST",
    body: form,
  });

  if (!response.ok || !response.body) {
    onError("pipeline", `HTTP ${response.status}`);
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";

    for (const line of lines) {
      if (!line.startsWith("data: ")) continue;
      try {
        const evt = JSON.parse(line.slice(6));
        if (evt.type === "transcript") onTranscript(evt.text);
        else if (evt.type === "llm_chunk") onLlmChunk(evt.text);
        else if (evt.type === "audio_url") onAudio(evt.url);
        else if (evt.type === "metrics" && onMetrics) {
          const { type: _, ...metricsData } = evt;
          onMetrics(metricsData);
        }
        else if (evt.type === "error") onError(evt.stage ?? "unknown", evt.message);
        else if (evt.type === "done") onDone();
      } catch {
        // skip malformed lines
      }
    }
  }
};

/**
 * Infer model type from name (and optionally image) when model_type is not available (e.g. Docker-only data).
 * Recognizes speech models via "whisper", "speech", "asr", or "speech_recognition" in name or image.
 */
export const getModelTypeFromName = (
  modelName: string,
  image?: string
): string => {
  const name = (modelName ?? "").toLowerCase();
  const imageStr = (image ?? "").toLowerCase();
  const combined = `${name} ${imageStr}`;

  if (combined.includes("yolo")) {
    return ModelType.ObjectDetectionModel;
  }
  if (combined.includes("face") && combined.includes("recognition")) {
    return ModelType.FaceRecognitionModel;
  }
  if (combined.includes("diffusion")) {
    return ModelType.ImageGeneration;
  }
  if (
    combined.includes("whisper") ||
    combined.includes("speech") ||
    combined.includes("asr") ||
    combined.includes("speech_recognition")
  ) {
    return ModelType.SpeechRecognitionModel;
  }
  if (combined.includes("tts")) {
    return ModelType.TTS;
  }
  if (combined.includes("embed") || combined.includes("bge")) {
    return ModelType.Embedding;
  }
  if (combined.includes("training") || combined.includes("finetune") || combined.includes("fine-tune")) {
    return ModelType.Training;
  }
  return ModelType.ChatModel;
};

export const checkDeployedModels = async (): Promise<boolean> => {
  try {
    const fetchedModels = await fetchModels();
    console.log("Fetched models:", fetchedModels);
    return fetchedModels !== null && fetchedModels.length > 0;
  } catch (error) {
    console.log("Error fetching models:", error);
    console.error("Error checking deployed models:", error);
    return false;
  }
};

/**
 * Fetch deployed models from the models-api endpoint
 * This provides more detailed information about deployed models than the docker status endpoint
 */
export const fetchDeployedModelsInfo = async (): Promise<
  DeployedModelInfo[]
> => {
  try {
    const response = await fetch(deployedModelsURL);
    if (!response.ok) {
      if (response.status === 404) {
        // No deployed models or endpoint not available
        return [];
      }
      throw new Error(`HTTP error! status: ${response.status}`);
    }

    const data = await response.json();

    // Transform the deployed models data into our format
    const modelsArray: DeployedModelInfo[] = Object.entries(data).map(
      ([id, modelData]: [string, any]) => ({
        id,
        modelName:
          modelData.model_impl?.model_name ||
          modelData.model_impl?.hf_model_id ||
          "Unknown Model",
        status: "deployed",
        model_type: modelData.model_impl?.model_type,
        internal_url: modelData.internal_url,
        health_url: modelData.health_url,
        max_model_len: modelData.max_model_len ?? null,
        tool_calling_enabled: modelData.tool_calling_enabled ?? false,
        thinking_toggle: modelData.thinking_toggle ?? false,
        host_weights_dir: modelData.host_weights_dir ?? null,
        model_impl: modelData.model_impl,
      })
    );

    return modelsArray;
  } catch (error) {
    console.error("Failed to fetch deployed models info:", error);
    return [];
  }
};

/**
 * Check if any models are currently deployed and return their count and names
 */
export const checkCurrentlyDeployedModels = async (): Promise<{
  hasDeployedModels: boolean;
  count: number;
  modelNames: string[];
}> => {
  try {
    const deployedModels = await fetchDeployedModelsInfo();
    return {
      hasDeployedModels: deployedModels.length > 0,
      count: deployedModels.length,
      modelNames: deployedModels.map((model) => model.modelName),
    };
  } catch (error) {
    console.error("Error checking currently deployed models:", error);
    return {
      hasDeployedModels: false,
      count: 0,
      modelNames: [],
    };
  }
};

// ----- Discover & Register External Containers -----

export interface DiscoveredContainer {
  id: string;
  name: string;
  image: string;
  status: string;
  port_bindings: Record<string, { HostIp: string; HostPort: string }[] | null>;
  /** Chips auto-detected from bound /dev/tenstorrent nodes. Non-null → enforced. */
  device_ids?: number[] | null;
}

export type DockerControlDiscoveryStatus =
  | "ok"
  | "unreachable"
  | "unconfigured";

export interface DiscoverContainersResult {
  containers: DiscoveredContainer[];
  dockerControlStatus: DockerControlDiscoveryStatus;
}

const parseDockerControlStatus = (
  headerValue: unknown
): DockerControlDiscoveryStatus => {
  const normalized =
    typeof headerValue === "string" ? headerValue.trim().toLowerCase() : "";
  if (normalized === "unreachable" || normalized === "unconfigured") {
    return normalized;
  }
  return "ok";
};

export const discoverContainersWithStatus =
  async (): Promise<DiscoverContainersResult> => {
    // no-cache so polling reflects connect/disconnect live
    const response = await axios.get<DiscoveredContainer[]>(
      "/docker-api/discover-containers/",
      { headers: { "Cache-Control": "no-cache" } }
    );
    const headers = response.headers as
      | { get?: (name: string) => unknown; [key: string]: unknown }
      | undefined;
    const rawHeader =
      typeof headers?.get === "function"
        ? headers.get("x-docker-control-status")
        : (headers?.["x-docker-control-status"] ??
          headers?.["X-Docker-Control-Status"]);

    return {
      containers: response.data,
      dockerControlStatus: parseDockerControlStatus(rawHeader),
    };
  };

export const discoverContainers = async (): Promise<DiscoveredContainer[]> => {
  const { containers } = await discoverContainersWithStatus();
  return containers;
};

export interface RegisterExternalModelRequest {
  container_id: string;
  // Identity/routes/port are derived server-side from the container; these are
  // only sent when the user provides them as a last-resort override.
  model_type?: string;
  model_name?: string;
  hf_model_id?: string;
}

export interface RegisterExternalModelResponse {
  status: string;
  container_id: string;
  container_name: string;
  corrections?: string[];
  message?: string;
}

export const registerExternalModel = async (
  req: RegisterExternalModelRequest
): Promise<RegisterExternalModelResponse> => {
  const response = await axios.post<RegisterExternalModelResponse>(
    "/docker-api/register-external/",
    req
  );
  return response.data;
};

export interface CatalogModel {
  model_name: string;
  model_type: string;
  hf_model_id: string;
  service_route: string;
  health_route: string;
  display_model_type?: string;
}

export const fetchModelCatalog = async (): Promise<CatalogModel[]> => {
  const response = await axios.get("/docker-api/catalog/");
  // Catalog endpoint returns { status, models: { [id]: {...} } }
  const models = response.data?.models;
  if (models && typeof models === "object" && !Array.isArray(models)) {
    return Object.values(models) as CatalogModel[];
  }
  return [];
};

// Coding-agent gateway (LiteLLM)
export interface CodingAgentModel {
  name: string;
  type: string;
  context_window?: number;
  max_tokens?: number;
}

// Coding-eligible but launched without vLLM tool-calling support, so unusable
// by coding agents until relaunched with the given flags.
export interface UnavailableCodingAgentModel extends CodingAgentModel {
  reason: string;
  relaunch_with: string | null;
}

export interface CodingAgentsInfo {
  litellm_enabled: boolean;
  health: "healthy" | "unreachable" | "disabled";
  gateway_port: number;
  openai_base_path: string;
  master_key: string;
  models: CodingAgentModel[];
  unavailable?: UnavailableCodingAgentModel[];
}

export const fetchCodingAgentsInfo = async (): Promise<CodingAgentsInfo> => {
  const response = await axios.get<CodingAgentsInfo>(`${modelAPIURL}coding-agents/`, {
    timeout: 10000,
    headers: { "Cache-Control": "no-cache" },
  });
  return response.data;
};

// Utility to extract short model name from container name
export function extractShortModelName(containerName: string): string {
  // Example: 'tt-metal-yolov4-src-base_p8001' => 'yolov4'
  // This regex looks for 'yolov4' or similar model names between dashes
  const match = containerName.match(/(?:^|-)yolov\d{0,2}(?:-|$)/i);
  if (match) {
    return match[0].replace(/^-|-?$/g, "");
  }
  // Fallback: try to extract the part after 'tt-metal-' and before '-src' or '_p'
  const fallback = containerName.match(/tt-metal-([^-_]+)/i);
  if (fallback && fallback[1]) {
    return fallback[1];
  }
  // If all else fails, return the original name
  return containerName;
}
