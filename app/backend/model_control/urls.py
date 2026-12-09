# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

# model_control/urls.py
from django.urls import path
from . import views
from .pipeline_views import VoicePipelineView
from . import research_views
from .deploy_proxy import deployment_proxy_view

urlpatterns = [
    # Generic passthrough to a running deployment (any method, streamed).
    path("proxy/<str:deploy_id>/", deployment_proxy_view),
    path("proxy/<str:deploy_id>/<path:path>", deployment_proxy_view),
    path("inference/", views.InferenceView.as_view()),
    path("agent/", views.AgentView.as_view()),
    path("agent/status/", views.AgentStatusView.as_view()),
    path("agent/auth-token/", views.AgentAuthTokenView.as_view()),
    # Deep research in Chat (research.py)
    path("research/", research_views.ResearchJobsView.as_view()),
    path("research/status/", research_views.ResearchStatusView.as_view()),
    path("research/<str:job_id>/", research_views.ResearchJobView.as_view()),
    path("research/<str:job_id>/stop/", research_views.ResearchStopView.as_view()),
    path("deployed/", views.DeployedModelsView.as_view()),
    path("model_weights/", views.ModelWeightsView.as_view()),
    path("image-generation/", views.ImageGenerationInferenceView.as_view()),
    path("image-generation-cloud/", views.ImageGenerationInferenceCloudView.as_view()),
    path("video-generation/", views.VideoGenerationInferenceView.as_view()),
    path("video-generation/status/<str:job_id>/", views.VideoGenerationStatusView.as_view()),
    path("video-generation/download/<str:job_id>/", views.VideoGenerationDownloadView.as_view()),
    path("object-detection/", views.ObjectDetectionInferenceView.as_view()),
    path("object-detection-cloud/", views.ObjectDetectionInferenceCloudView.as_view()),
    path("speech-recognition/", views.SpeechRecognitionInferenceView.as_view()),
    path("speech-recognition-cloud/", views.SpeechRecognitionInferenceCloudView.as_view()),
    path("ocr/", views.OcrInferenceView.as_view()),
    path("face-recognition/recognize/", views.FaceRecognitionRecognizeView.as_view()),
    path("face-recognition/register/", views.FaceRecognitionRegisterView.as_view()),
    path("face-recognition/faces/", views.FaceRecognitionListView.as_view()),
    path("face-recognition/faces/<str:name>/", views.FaceRecognitionDeleteView.as_view()),
    path("tts/", views.TtsInferenceView.as_view()),
    path("embedding/", views.EmbeddingInferenceView.as_view()),
    path("pipeline/voice/", VoicePipelineView.as_view()),
    path("health/", views.ModelHealthView.as_view()),
    path("inference_cloud/", views.InferenceCloudView.as_view()),
    path("logs/<str:container_id>/", views.ContainerLogsView.as_view(), name="container-logs"),
    path("api-info/", views.ModelAPIInfoView.as_view()),
    # Coding-agent gateway (LiteLLM) — OpenAI-compatible upstream + UI helper
    path("openai/v1/chat/completions", views.OpenAIChatCompletionsView.as_view()),
    path("openai/v1/models", views.OpenAIModelsView.as_view()),
    path("openai/v1/embeddings", views.OpenAIEmbeddingsView.as_view()),
    path("openai/v1/images/generations", views.OpenAIImagesGenerationsView.as_view()),
    path("openai/v1/audio/speech", views.OpenAIAudioSpeechView.as_view()),
    path("openai/v1/audio/transcriptions", views.OpenAIAudioTranscriptionsView.as_view()),
    path("coding-agents/", views.CodingAgentsView.as_view()),
    # Per-app API keys for the OpenAI-compatible endpoint above
    path("app-keys/", views.AppKeysView.as_view()),
    path("app-keys/<str:key_id>/", views.AppKeyDetailView.as_view()),
    # App marketplace — companion apps wired to the same gateway
    path("marketplace/apps/", views.MarketplaceAppsView.as_view()),
    path("marketplace/apps/<str:app_id>/launch/", views.MarketplaceLaunchView.as_view()),
    path("marketplace/apps/<str:app_id>/stop/", views.MarketplaceStopView.as_view()),
]
