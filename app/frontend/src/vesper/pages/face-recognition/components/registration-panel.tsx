// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useRef } from "react";
import { Button } from "@tenstorrent/vesper/button";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import {
  Close,
  Reset,
  Spinner,
  Trash,
  Upload,
  UserMultiple,
} from "@tenstorrent/vesper/icons";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";

/** Enroll a person from the camera or a photo, and manage who is enrolled. */
export function RegistrationPanel({
  registeredFaces,
  name,
  onNameChange,
  isRegistering,
  isCameraOn,
  selectedFile,
  onSelectFile,
  onCapture,
  onEnroll,
  onDelete,
  onRefresh,
}: {
  registeredFaces: string[];
  name: string;
  onNameChange(name: string): void;
  isRegistering: boolean;
  isCameraOn: boolean;
  selectedFile: File | null;
  onSelectFile(file: File | null): void;
  onCapture(): void;
  onEnroll(): void;
  onDelete(name: string): void;
  onRefresh(): void;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const enrolled = Array.isArray(registeredFaces) ? registeredFaces : [];
  const hasName = name.trim().length > 0;

  return (
    <section
      aria-label="Register a face"
      className="flex flex-col gap-vesper-6 p-vesper-6 rounded-vesper-4 border border-vesper-border-secondary bg-vesper-background-primary"
    >
      <div className="flex items-center justify-between gap-vesper-3">
        <Typography
          as="h3"
          variant="heading-xs"
          className="text-vesper-text-primary"
        >
          Register a face
        </Typography>
        <div className="flex items-center gap-vesper-2">
          <Typography
            as="span"
            variant="label-xs"
            className="flex items-center gap-vesper-1 text-vesper-text-tertiary"
          >
            <UserMultiple className="w-4 h-4" aria-hidden />
            {enrolled.length} enrolled
          </Typography>
          <IconButton
            type="button"
            size="xs"
            variant="ghost"
            icon={<Reset />}
            aria-label="Refresh enrolled faces"
            onClick={onRefresh}
          />
        </div>
      </div>

      <label className="flex flex-col gap-vesper-2">
        <Typography
          as="span"
          variant="label-sm"
          className="text-vesper-text-secondary"
        >
          Name
        </Typography>
        <TextInput
          placeholder="Who is this?"
          value={name}
          disabled={isRegistering}
          onChange={(e) => onNameChange(e.target.value)}
        />
      </label>

      <div className="flex flex-wrap gap-vesper-3">
        <Button
          type="button"
          size="sm"
          disabled={isRegistering || !hasName || !isCameraOn}
          iconLeft={isRegistering && <Spinner className="animate-spin" />}
          onClick={onCapture}
        >
          Capture from camera
        </Button>
        <input
          ref={fileRef}
          type="file"
          accept="image/*"
          aria-label="Choose a photo to enroll"
          className="hidden"
          onChange={(e) => {
            onSelectFile(e.target.files?.[0] || null);
            e.target.value = "";
          }}
        />
        <Button
          type="button"
          size="sm"
          variant="subtle"
          iconLeft={<Upload />}
          onClick={() => fileRef.current?.click()}
        >
          Upload a photo
        </Button>
      </div>

      {selectedFile && (
        <div className="flex items-center gap-vesper-3 px-vesper-3 py-vesper-2 rounded-vesper-2 bg-vesper-tint-neutral-100">
          <Typography
            variant="label-sm-mono"
            className="flex-1 min-w-0 truncate text-vesper-text-secondary"
          >
            {selectedFile.name}
          </Typography>
          <Button
            type="button"
            size="xs"
            disabled={isRegistering || !hasName}
            onClick={onEnroll}
          >
            Enroll
          </Button>
          <IconButton
            type="button"
            size="xs"
            variant="ghost"
            icon={<Close />}
            aria-label="Remove the selected photo"
            onClick={() => onSelectFile(null)}
          />
        </div>
      )}

      <div className="flex flex-col gap-vesper-2">
        <Typography
          as="h4"
          variant="label-sm"
          className="text-vesper-text-secondary"
        >
          Enrolled faces
        </Typography>
        {enrolled.length === 0 ? (
          <Typography variant="copy-sm" className="text-vesper-text-tertiary">
            No one is enrolled yet. Enter a name and capture a face to start.
          </Typography>
        ) : (
          <ul className="flex flex-col">
            {enrolled.map((faceName) => (
              <li
                key={faceName}
                className="flex items-center gap-vesper-3 py-vesper-2 border-b border-vesper-border-tertiary last:border-b-0"
              >
                <Typography
                  as="span"
                  variant="copy-sm"
                  className="flex-1 min-w-0 truncate text-vesper-text-primary"
                >
                  {faceName}
                </Typography>
                <IconButton
                  type="button"
                  size="xs"
                  variant="ghost"
                  icon={<Trash />}
                  aria-label={`Delete ${faceName}`}
                  onClick={() => onDelete(faceName)}
                />
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
