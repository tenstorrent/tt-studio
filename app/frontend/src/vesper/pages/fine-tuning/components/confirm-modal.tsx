// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Button } from "@tenstorrent/vesper/button";
import { Modal } from "@tenstorrent/vesper/modal";

/**
 * A "are you sure?" step for destructive actions. Confirming closes it and
 * hands over to `onConfirm`, which keeps running (and reports) on its own.
 */
export function ConfirmModal({
  open,
  title,
  description,
  confirmText,
  onConfirm,
  onClose,
}: {
  open: boolean;
  title: string;
  description: string;
  confirmText: string;
  onConfirm(): void;
  onClose(): void;
}) {
  return (
    <Modal
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
      title={title}
      description={description}
      width={480}
      className="text-left"
    >
      <div className="flex justify-end gap-vesper-6">
        <Button size="lg" variant="tertiary" onClick={onClose}>
          Cancel
        </Button>
        <Button
          size="lg"
          variant="danger"
          onClick={() => {
            onClose();
            onConfirm();
          }}
        >
          {confirmText}
        </Button>
      </div>
    </Modal>
  );
}
