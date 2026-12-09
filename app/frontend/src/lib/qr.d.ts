// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

export interface QrCode {
  size: number;
  version: number;
  mask: number;
  /** One byte per module, row-major: 1 = dark. */
  dark: Uint8Array;
}
export declare const MAX_VERSION: number;
export declare function byteCapacity(version: number): number;
export declare function encodeQr(data: Uint8Array, options?: { version?: number; mask?: number }): QrCode | null;
