// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Typography } from "@tenstorrent/vesper/typography";
import { EmptyPill } from "@/src/vesper/components/empty-pill";
import { ModelToolbar } from "@/src/vesper/components/model-toolbar";
import { useHealthyModels } from "@/src/vesper/hooks/use-healthy-models";
import { CameraPanel } from "./components/camera-panel";
import { RegistrationPanel } from "./components/registration-panel";
import { SubjectsPanel } from "./components/subjects-panel";
import { useFaceRecognition } from "./use-face-recognition";

/** The camera and enrolment panels for one picked model. */
function FaceRecognition({ modelID }: { modelID: string }) {
  const face = useFaceRecognition(modelID);

  return (
    <div className="grid items-start gap-vesper-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      <CameraPanel
        videoRef={face.videoRef}
        canvasRef={face.canvasRef}
        isCameraOn={face.isCameraOn}
        isLiveMode={face.isLiveMode}
        detections={face.detections}
        inferenceMs={face.inferenceMs}
        recognitionError={face.recognitionError}
        verifiedUser={face.verifiedUser}
        verifiedSnapshot={face.verifiedSnapshot}
        autoRedirectCountdown={face.autoRedirectCountdown}
        onStart={face.startCamera}
        onStop={face.stopCamera}
        onProceed={face.goToVoiceAgent}
        onDismiss={face.dismissVerification}
      />
      <div className="flex flex-col gap-vesper-6">
        <SubjectsPanel detections={face.detections} />
        <RegistrationPanel
          registeredFaces={face.registeredFaces}
          name={face.newFaceName}
          onNameChange={face.setNewFaceName}
          isRegistering={face.isRegistering}
          isCameraOn={face.isCameraOn}
          selectedFile={face.selectedFile}
          onSelectFile={face.setSelectedFile}
          onCapture={face.registerFromCamera}
          onEnroll={face.registerFace}
          onDelete={face.deleteFace}
          onRefresh={face.fetchRegisteredFaces}
        />
      </div>
    </div>
  );
}

export default function FaceRecognitionPage() {
  const { models, isLoading, selected, setSelectedId } =
    useHealthyModels("face_recognition");

  return (
    <div className="h-full flex flex-col text-left">
      <ModelToolbar
        models={models}
        isLoading={isLoading}
        value={selected?.id ?? null}
        onChange={setSelectedId}
        emptyText="No face recognition model is ready."
      />
      <div className="flex-1 min-h-0 overflow-auto">
        <div className="w-full max-w-6xl mx-auto flex flex-col gap-vesper-8 px-vesper-6 py-vesper-8">
          <header className="flex flex-col gap-vesper-2">
            <Typography
              as="h2"
              variant="heading-md"
              className="text-vesper-text-primary"
            >
              Face Recognition
            </Typography>
            <Typography
              variant="copy-md"
              className="text-vesper-text-secondary"
            >
              Recognize enrolled people on the camera. A confident match
              continues to the Voice Agent.
            </Typography>
          </header>

          {selected ? (
            // a new model has its own enrolled faces, so start it fresh
            <FaceRecognition key={selected.id} modelID={selected.id} />
          ) : isLoading ? (
            <Skeleton height="28rem" className="rounded-vesper-4" />
          ) : (
            <div className="flex flex-col items-center gap-vesper-4 py-vesper-16 text-center">
              <EmptyPill>No face recognition model is ready</EmptyPill>
              <Typography
                variant="copy-sm"
                className="max-w-md text-vesper-text-secondary"
              >
                Deploy a face recognition model from the Deployments page to
                start recognizing faces.
              </Typography>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
