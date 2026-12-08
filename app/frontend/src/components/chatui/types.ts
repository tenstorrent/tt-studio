// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import React from "react";
// File and Media Types
export interface ImageUrl {
  url: string;
  detail?: string;
}

export interface FileData {
  id?: string;
  name: string;
  type: "text" | "image_url" | "document" | "audio" | "video";
  size?: number;
  created_at?: string;
  blob?: Blob;
  url?: string;
  mime_type?: string;
  duration?: number;
  thumbnail_url?: string;

  // Type-specific fields
  text?: string;
  image_url?: ImageUrl;
  document_url?: string;
  audio_url?: string;
  video_url?: string;
}

// Chat and Message Types
export interface SourceLink {
  title: string;
  url: string;
}

export interface ChatMessage {
  id: string;
  sender: "user" | "assistant";
  text: string;
  files?: FileData[];
  inferenceStats?: InferenceStats;
  ragDatasource?: RagDataSource;
  isStopped?: boolean;
  finishReason?: string | null;
  timing?: TimingInfo;
  sources?: SourceLink[];
  modelName?: string;
  /** A deep research answer: the job whose progress and report it shows. */
  researchJobId?: string;
}

export type MessageContent =
  | {
      type: "text";
      text: string;
    }
  | {
      type: "image_url";
      image_url: {
        url: string;
      };
    };

export type InferenceMessage = {
  role: "user" | "assistant";
  content: MessageContent[];
};

// RAG Types
export interface RagDataSource {
  id: string;
  name: string;
  metadata?: {
    created_at?: string;
    embedding_func_name?: string;
    last_uploaded_document?: string;
    // Set by the backend on collections it seeds itself, rather than ones the
    // user created (see vector_db_control/apps.py).
    type?: string;
    created_by?: string;
  };
}

// One ranked chunk from POST /collections-api/retrieve
export interface RetrieveResultItem {
  id: string;
  text: string;
  collection: string;
  source?: string | null;
  score?: number;
  distance?: number | null;
  metadata?: Record<string, unknown> | null;
}

export interface RetrieveResponse {
  documents: string[];
  results: RetrieveResultItem[];
  query?: { original: string; effective: string; rewritten: boolean };
  meta?: { reranker_used?: boolean; latency_ms?: number };
}

// Timing breakdown for a single inference request
export interface TimingInfo {
  httpResponse: number;      // ms: send → HTTP 200
  firstRead: number | null;  // ms: → first bytes in body
  firstSSE: number | null;   // ms: → first parseable SSE event
  firstToken: number | null; // ms: → first content or thinking token
  total: number;             // ms: → stream complete
  hasServerTtft: boolean;
  hasServerTps: boolean;
}

// Inference Types
export interface InferenceRequest {
  deploy_id: string;
  text: string;
  files?: FileData[];
  temperature?: number; // 0-2, default 1
  max_tokens?: number; // 1-2048, default 512
  top_p?: number; // 0-1, default 0.9
  top_k?: number; // 1-100, default 20
  seed?: number; // 0 = random, >0 = reproducible
  // Passed through to vLLM's chat template (e.g. { enable_thinking: false } to
  // keep reasoning models such as Qwen3 from thinking out loud).
  chat_template_kwargs?: Record<string, unknown>;
  // Raw completion mode: when set, the request is sent to the model's
  // /v1/completions endpoint with this exact prompt string (no chat-template
  // wrapping). Used to test fine-tuned models in their training format.
  prompt?: string;
  // Stop sequences forwarded to vLLM in completion mode so generation halts at
  // the next record boundary (e.g. the template's section headers).
  stop?: string[];
  stream_options?: {
    include_usage: boolean;
    continuous_usage_stats: boolean;
  };
}

export interface TokenTimestamp {
  count: number;          // completion_tokens at this point
  timestamp: number;      // performance.now() value
  promptTokens: number;   // from usage.prompt_tokens
  totalTokens: number;    // from usage.total_tokens
}

export interface ProgressiveStats {
  tokensGenerated: number;
  tokensPerSecond: number;
  elapsedSeconds: number;
}

export interface HardwareMetrics {
  power_watts?: number;
  temperature_c?: number;
  aiclk_mhz?: number;
  voltage?: number;
  board_type?: string;
}

export interface InferenceStats {
  user_ttft_s?: number;
  user_tpot?: number;
  tokens_decoded?: number;
  tokens_prefilled?: number;
  context_length?: number;
  startTime?: string;
  endTime?: string;
  totalDuration?: number;
  tokensPerSecond?: number;
  promptTokens?: number;
  completionTokens?: number;
  totalTokens?: number;
  total_time_ms?: number;

  // NEW fields for enhanced metrics
  client_ttft_ms?: number;        // Client-measured TTFT
  network_latency_ms?: number;    // Derived: client_ttft - backend_ttft
  token_timestamps?: TokenTimestamp[];  // Per-token timing data
  itl?: number[];                 // Inter-token latencies in ms — vLLM-style ITL list
  tps?: number;                   // Tokens/sec — server-reported or client-calculated
  timing?: TimingInfo;
  reasoning_tokens?: number;      // Number of tokens spent in thinking phase
  thinking_duration_ms?: number;  // ms from first thinking token → first content token

  // Hardware & efficiency metrics
  hardware?: HardwareMetrics;
  tps_per_watt?: number;          // Efficiency: tok/s per watt

  // Mode flag — true when stats come from the search agent flow
  isAgentMode?: boolean;
}

// Component Props Types
export interface InputAreaProps {
  textInput: string;
  setTextInput: React.Dispatch<React.SetStateAction<string>>;
  handleInference: (input: string, files: FileData[]) => void;
  isStreaming: boolean;
  isListening: boolean;
  setIsListening: (isListening: boolean) => void;
  files: FileData[];
  setFiles: React.Dispatch<React.SetStateAction<FileData[]>>;
}

export interface InferenceStatsProps {
  stats: InferenceStats | undefined;
  modelName?: string | null;
}

export interface StreamingMessageProps {
  content: string;
  isStreamFinished: boolean;
  isStopped?: boolean;
  progressiveStats?: ProgressiveStats;
}

export interface HistoryPanelProps {
  chatHistory: ChatMessage[][];
  onSelectThread: (index: number) => void;
  onDeleteThread: (index: number) => void;
  onCreateNewThread: () => void;
}

export interface FileDisplayProps {
  files: FileData[];
  minimizedFiles: Set<string>;
  toggleMinimizeFile: (fileId: string) => void;
  onFileClick: (fileUrl: string, fileName: string) => void;
}

export interface FileViewerDialogProps {
  file: { url: string; name: string; isImage: boolean } | null;
  onClose: () => void;
}

// Voice Input Types
export interface SpeechRecognitionAlternative {
  transcript: string;
  confidence: number;
}

export interface SpeechRecognitionResult {
  [index: number]: SpeechRecognitionAlternative;
  isFinal: boolean;
  length: number;
}

export interface SpeechRecognitionResultList {
  [index: number]: SpeechRecognitionResult;
  length: number;
}

export interface SpeechRecognitionEvent extends Event {
  results: SpeechRecognitionResultList;
  resultIndex: number;
}

export interface SpeechRecognitionErrorEvent extends Event {
  error: string;
  message: string;
}

export interface SpeechRecognition extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: SpeechRecognitionEvent) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEvent) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

export interface VoiceInputProps {
  onTranscript: (transcript: string) => void;
  isListening: boolean;
  setIsListening: (isListening: boolean) => void;
  /** Deploy ID of the speech recognition model; null routes to the cloud endpoint. */
  deployId?: string | null;
}

// Model Types
export interface Model {
  id?: string;
  containerID?: string;
  name?: string;
  modelName?: string;
  modelSize?: string;
  baseModel?: string;
  task?: string;
  status?: string;
  model_type?: string;
}

// Global Type Declarations
declare global {
  interface Window {
    SpeechRecognition: new () => SpeechRecognition;
    webkitSpeechRecognition: new () => SpeechRecognition;
  }
}
