// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/*
 * Route Configuration
 * ------------------
 * This file contains the configuration for all application routes.
 *
 * Usage:
 * 1. Import this file: import { getRoutes } from './route-config';
 * 2. Get routes: const routes = getRoutes();
 *
 * Adding Routes:
 * {
 *   path: "/example",
 *   element: <ExampleComponent />,
 *   condition: true // optional, route will only be included if condition is true
 * }
 *
 * Notes:
 * - All routes will automatically be wrapped with the shared app Layout
 * - Use the 'condition' property for feature flags or environment-specific routes
 */

/**
 * @VITE_ENABLE_DEPLOYED
 * Controls which home page is shown as the default route and whether
 * the deployed home page is available as a separate route.
 * Values: "true" | "false"
 * Default: If not set or any value other than "true", deployed mode is disabled.
 * Effects:
 * - When "true": DeployedHomePage is used for the root route which is the ai playground home (/)
 * - When "false": HomePage is used for the root route and is the tt-studio home (/) and
 *                 DeployedHomePage is available at /deployed-home
 */

// Read environment variable for Vite
const isDeployedEnabled = import.meta.env.VITE_ENABLE_DEPLOYED === "true";
const isRagAdminEnabled = import.meta.env.VITE_ENABLE_RAG_ADMIN === "true";

import React from "react";
import { Navigate } from "react-router-dom";
import HardwarePage from "@/src/vesper/pages/hardware";
import SettingsPage from "@/src/vesper/pages/settings";
import DeploymentsPage from "@/src/vesper/pages/deployments";
import RegisterModelPage from "@/src/vesper/pages/register-model";
import ChatPage from "@/src/vesper/pages/chat";
import KnowledgeBasePage from "@/src/vesper/pages/knowledge-base";
import LogsPage from "@/src/vesper/pages/logs";
import ObjectDetectionPage from "@/src/vesper/pages/object-detection";
import FaceRecognitionPage from "@/src/vesper/pages/face-recognition";
import DeployedHomePage from "../pages/DeployedHomePage";
import NotFoundPage from "@/src/vesper/pages/not-found";
import RagAdminPage from "../pages/RagAdminPage";
import ImageGenPage from "@/src/vesper/pages/image-generation";
import VoiceAgentPage from "@/src/vesper/pages/voice-agent";
import SpeechToTextPage from "@/src/vesper/pages/speech-to-text";
import OcrPage from "../pages/OcrPage";
import ApiPage from "@/src/vesper/pages/api";
import DeploymentHistoryPage from "@/src/vesper/pages/deployment-history";
import TextToSpeechPage from "@/src/vesper/pages/text-to-speech";
import EmbeddingPage from "@/src/vesper/pages/embedding";
import WelcomePage from "@/src/vesper/pages/welcome";
import WorkflowsPage from "../pages/WorkflowsPage";
import CanvasPage from "../pages/CanvasPage";
import VideoGenPage from "@/src/vesper/pages/video-generation";
import FineTuningPage from "@/src/vesper/pages/fine-tuning";
import TrainingJobDetailPage from "../pages/TrainingJobDetailPage";
import AppsPage from "@/src/vesper/pages/apps";
import WhatsNewPage from "@/src/vesper/pages/whats-new";

// Define route configuration type
export interface RouteConfig {
  path: string;
  element: React.ReactNode;
  condition?: boolean;
  hideFooter?: boolean;
  hideHeader?: boolean;
  hideSidebar?: boolean;
  title?: string;
}

// keep these paths as constants so if they get changed, they update in the sidebar automatically
export const HOMEPAGE_PATH = "/";
export const DEPLOYMENTS_PATH = "/models-deployed";
export const DEPLOYMENT_HISTORY_PATH = "/deployment-history";
export const KNOWLEDGE_BASE_PATH = "/rag-management";
export const SETTINGS_PATH = "/settings";
export const WHATS_NEW_PATH = "/whats-new";
export const REGISTER_MODEL_PATH = "/register-model";
export const APPS_PATH = "/apps";

// Function to generate routes based on environment variables
export const getRoutes = (): RouteConfig[] => {
  return [
    {
      path: HOMEPAGE_PATH,
      element: <HardwarePage />,
      condition: true,
      title: "Hardware",
    },
    {
      path: REGISTER_MODEL_PATH,
      element: <RegisterModelPage />,
      condition: true,
      title: "Register Model",
    },
    {
      path: DEPLOYMENTS_PATH,
      element: <DeploymentsPage />,
      condition: true,
      title: "Deployments",
    },
    {
      path: "/chat",
      element: <ChatPage />,
      condition: true,
      title: "Chat",
    },
    {
      path: KNOWLEDGE_BASE_PATH,
      element: <KnowledgeBasePage />,
      condition: true,
      title: "Knowledge Base",
    },
    {
      path: "/logs",
      element: <LogsPage />,
      condition: true,
      title: "Logs",
    },
    {
      path: "/object-detection",
      element: <ObjectDetectionPage />,
      condition: true,
      title: "Object Detection",
    },
    {
      path: "/face-recognition",
      element: <FaceRecognitionPage />,
      condition: true,
      title: "Face Recognition",
    },
    {
      path: "/deployed-home",
      element: <DeployedHomePage />,
      condition: !isDeployedEnabled,
    },
    {
      path: "/rag-admin",
      element: <RagAdminPage />,
      condition: isRagAdminEnabled, // Only enable if the env flag is set
    },
    {
      path: "/image-generation",
      element: <ImageGenPage />,
      condition: true,
      title: "Image Generation",
    },
    {
      path: "/voice-agent",
      element: <VoiceAgentPage />,
      condition: true,
      title: "Voice Agent",
    },
    {
      path: "/speech-to-text",
      element: <SpeechToTextPage />,
      condition: true,
      title: "Speech to Text",
    },
    {
      path: "/ocr",
      element: <OcrPage />,
      condition: true,
    },
    {
      path: "/api-info/:modelId",
      element: <ApiPage />,
      condition: true,
      title: "API",
    },
    {
      path: DEPLOYMENT_HISTORY_PATH,
      element: <DeploymentHistoryPage />,
      condition: true,
      title: "Deployment History",
    },
    {
      path: "/tts",
      element: <TextToSpeechPage />,
      condition: true,
      title: "Text to Speech",
    },
    {
      path: "/embedding",
      element: <EmbeddingPage />,
      condition: true,
      title: "Embedding",
    },
    {
      path: "/workflows",
      element: <WorkflowsPage />,
      condition: true,
    },
    {
      path: "/canvas",
      element: <CanvasPage />,
      condition: true,
    },
    {
      path: "/video-generation",
      element: <VideoGenPage />,
      condition: true,
      title: "Video Generation",
    },
    {
      path: "/training",
      element: <FineTuningPage />,
      condition: true,
      title: "Fine-tuning",
    },
    {
      path: "/training/:jobId",
      element: <TrainingJobDetailPage />,
      condition: true,
    },
    {
      path: APPS_PATH,
      element: <AppsPage />,
      condition: true,
      title: "Apps",
    },
    {
      // Redirect old voice-pipeline route to voice-agent
      path: "/voice-pipeline",
      element: <Navigate to="/voice-agent" replace />,
      condition: true,
    },
    {
      path: "/welcome",
      element: <WelcomePage />,
      condition: true,
      hideHeader: true,
      hideSidebar: true,
    },
    {
      path: WHATS_NEW_PATH,
      element: <WhatsNewPage />,
      condition: true,
      title: "What's new",
    },
    {
      path: SETTINGS_PATH,
      element: <SettingsPage />,
      condition: true,
      title: "Settings",
    },
    {
      // catch all for all other routes
      path: "*",
      element: <NotFoundPage />,
      condition: true, // always include this route
    },
  ];
};
