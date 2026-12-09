// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// QR Model 2 encoder (byte mode, error correction level M, versions 1-19), dependency-free. Used to show a
// pairing link as a QR code in Settings → Pair a device.

/* eslint-disable */

const MAX_VERSION = 19;
const BLOCKS = [
  [10, 1, 16, 0],
  [16, 1, 28, 0],
  [26, 1, 44, 0],
  [18, 2, 32, 0],
  [24, 2, 43, 0],
  [16, 4, 27, 0],
  [18, 4, 31, 0],
  [22, 2, 38, 2],
  [22, 3, 36, 2],
  [26, 4, 43, 1],
  [30, 1, 50, 4],
  [22, 6, 36, 2],
  [22, 8, 37, 1],
  [24, 4, 40, 5],
  [24, 5, 41, 5],
  [28, 7, 45, 3],
  [28, 10, 46, 1],
  [26, 9, 43, 4],
  [26, 3, 44, 11]
];
const ALIGNMENT = [
  [],
  [6, 18],
  [6, 22],
  [6, 26],
  [6, 30],
  [6, 34],
  [6, 22, 38],
  [6, 24, 42],
  [6, 26, 46],
  [6, 28, 50],
  [6, 30, 54],
  [6, 32, 58],
  [6, 34, 62],
  [6, 26, 46, 66],
  [6, 26, 48, 70],
  [6, 26, 50, 74],
  [6, 30, 54, 78],
  [6, 30, 56, 82],
  [6, 30, 58, 86]
];
const EXP = new Uint8Array(512);
const LOG = new Uint8Array(256);
for (let i = 0, x = 1; i < 255; i++) {
  EXP[i] = x;
  LOG[x] = i;
  x = x << 1 ^ (x & 128 ? 285 : 0);
}
for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
const multiply = (a, b) => a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]];
function dataCapacity(version) {
  const [, short, length, long] = BLOCKS[version - 1];
  return short * length + long * (length + 1);
}
function byteCapacity(version) {
  return Math.floor((dataCapacity(version) * 8 - 4 - (version < 10 ? 8 : 16)) / 8);
}
function remainder(data, degree) {
  let generator = [1];
  for (let i = 0; i < degree; i++) {
    const next = new Array(generator.length + 1).fill(0);
    generator.forEach((value, j) => {
      next[j] = next[j] ^ value;
      next[j + 1] = next[j + 1] ^ multiply(value, EXP[i]);
    });
    generator = next;
  }
  const result = new Uint8Array(degree);
  for (const byte of data) {
    const factor = byte ^ result[0];
    result.copyWithin(0, 1);
    result[degree - 1] = 0;
    for (let j = 0; j < degree; j++) result[j] = result[j] ^ multiply(generator[j + 1], factor);
  }
  return result;
}
function codewords(data, version) {
  const capacity = dataCapacity(version), bits = [];
  const put = (value, length2) => {
    for (let i = length2 - 1; i >= 0; i--) bits.push(value >>> i & 1);
  };
  put(4, 4);
  put(data.length, version < 10 ? 8 : 16);
  for (const byte of data) put(byte, 8);
  put(0, Math.min(4, capacity * 8 - bits.length));
  while (bits.length % 8) bits.push(0);
  const stream = new Uint8Array(capacity);
  for (let i = 0; i < bits.length; i += 8) stream[i / 8] = bits.slice(i, i + 8).reduce((acc, bit) => acc << 1 | bit, 0);
  for (let i = bits.length / 8, pad = 236; i < capacity; i++, pad ^= 236 ^ 17) stream[i] = pad;
  const [degree, short, length, long] = BLOCKS[version - 1], blocks = [], checks = [];
  for (let b = 0, at = 0; b < short + long; b++) {
    const size = length + (b < short ? 0 : 1), block = stream.subarray(at, at + size);
    blocks.push(block);
    checks.push(remainder(block, degree));
    at += size;
  }
  const result = [];
  for (let i = 0; i <= length; i++) for (const block of blocks) if (i < block.length) result.push(block[i]);
  for (let i = 0; i < degree; i++) for (const check of checks) result.push(check[i]);
  const output = Uint8Array.from(result);
  bits.fill(0);
  stream.fill(0);
  result.fill(0);
  for (const check of checks) check.fill(0);
  return output;
}
function bch(value, generator, degree) {
  let rest = value << degree;
  for (let bit = 31 - Math.clz32(rest); bit >= degree; bit--) if (rest & 1 << bit) rest ^= generator << bit - degree;
  return value << degree | rest;
}
const formatBits = (mask) => bch(mask, 1335, 10) ^ 21522;
const versionBits = (version) => bch(version, 7973, 12);
const MASKS = [
  (r, c) => (r + c) % 2 === 0,
  (r) => r % 2 === 0,
  (_, c) => c % 3 === 0,
  (r, c) => (r + c) % 3 === 0,
  (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0,
  (r, c) => r * c % 2 + r * c % 3 === 0,
  (r, c) => (r * c % 2 + r * c % 3) % 2 === 0,
  (r, c) => ((r + c) % 2 + r * c % 3) % 2 === 0
];
function base(version) {
  const size = 17 + 4 * version, dark = new Uint8Array(size * size), reserved = new Uint8Array(size * size);
  const set = (row, column, value) => {
    dark[row * size + column] = value ? 1 : 0;
    reserved[row * size + column] = 1;
  };
  for (const [top, left] of [[0, 0], [0, size - 7], [size - 7, 0]]) {
    for (let r = -1; r <= 7; r++) for (let c = -1; c <= 7; c++) {
      const row = top + r, column = left + c;
      if (row < 0 || row >= size || column < 0 || column >= size) continue;
      const ring = Math.max(Math.abs(r - 3), Math.abs(c - 3));
      set(row, column, ring !== 2 && ring !== 4);
    }
  }
  for (let i = 8; i < size - 8; i++) {
    set(6, i, i % 2 === 0);
    set(i, 6, i % 2 === 0);
  }
  const centres = ALIGNMENT[version - 1], last = centres.length - 1;
  centres.forEach((row, a) => centres.forEach((column, b) => {
    if (a === 0 && b === 0 || a === 0 && b === last || a === last && b === 0) return;
    for (let r = -2; r <= 2; r++) for (let c = -2; c <= 2; c++) set(row + r, column + c, Math.max(Math.abs(r), Math.abs(c)) !== 1);
  }));
  for (let i = 0; i < 9; i++) {
    reserved[8 * size + i] = 1;
    reserved[i * size + 8] = 1;
  }
  for (let i = 0; i < 8; i++) {
    reserved[8 * size + size - 1 - i] = 1;
    reserved[(size - 1 - i) * size + 8] = 1;
  }
  set(size - 8, 8, true);
  if (version >= 7) {
    const bits = versionBits(version);
    for (let i = 0; i < 18; i++) {
      const value = (bits >>> i & 1) === 1, a = size - 11 + i % 3, b = Math.floor(i / 3);
      set(b, a, value);
      set(a, b, value);
    }
  }
  return { size, dark, reserved };
}
function format(size, dark, mask) {
  const bits = formatBits(mask), bit = (i) => bits >>> i & 1;
  for (let i = 0; i < 6; i++) dark[i * size + 8] = bit(i);
  dark[7 * size + 8] = bit(6);
  dark[8 * size + 8] = bit(7);
  dark[8 * size + 7] = bit(8);
  for (let i = 9; i < 15; i++) dark[8 * size + 14 - i] = bit(i);
  for (let i = 0; i < 8; i++) dark[8 * size + size - 1 - i] = bit(i);
  for (let i = 8; i < 15; i++) dark[(size - 15 + i) * size + 8] = bit(i);
}
function dataPositions(version) {
  const { size, reserved } = base(version), order = [];
  for (let right = size - 1, upward = true; right >= 1; right -= 2, upward = !upward) {
    if (right === 6) right = 5;
    for (let step = 0; step < size; step++) {
      const row = upward ? size - 1 - step : step;
      for (const column of [right, right - 1]) if (!reserved[row * size + column]) order.push(row * size + column);
    }
  }
  return Uint32Array.from(order);
}
function penalty(size, dark) {
  let score = 0, count = 0;
  const at = (row, column) => dark[row * size + column];
  for (let line = 0; line < 2; line++) for (let i = 0; i < size; i++) {
    const cell = (j) => line === 0 ? at(i, j) : at(j, i);
    for (let j = 0, run = 0; j <= size; j++) {
      if (j < size && run > 0 && cell(j) === cell(j - 1)) {
        run++;
        continue;
      }
      if (run >= 5) score += run - 2;
      run = 1;
    }
    const outside = (j) => j < 0 || j >= size ? 0 : cell(j);
    for (let j = -4; j < size; j++) {
      const core = [1, 0, 1, 1, 1, 0, 1].every((value, k) => outside(j + k) === value);
      if (!core) continue;
      const before = [1, 2, 3, 4].every((k) => outside(j - k) === 0), after = [7, 8, 9, 10].every((k) => outside(j + k) === 0);
      if (before) score += 40;
      if (after) score += 40;
    }
  }
  for (let r = 0; r + 1 < size; r++) for (let c = 0; c + 1 < size; c++) {
    const v = at(r, c);
    if (v === at(r, c + 1) && v === at(r + 1, c) && v === at(r + 1, c + 1)) score += 3;
  }
  for (const value of dark) count += value;
  return score + 10 * Math.floor(Math.abs(count * 20 - size * size * 10) / (size * size));
}
function encodeQr(data, options = {}) {
  let version = options.version ?? 1;
  while (version <= MAX_VERSION && byteCapacity(version) < data.length) version++;
  if (version > MAX_VERSION || byteCapacity(version) < data.length || options.version !== void 0 && version !== options.version) return null;
  const { size, dark, reserved } = base(version), words = codewords(data, version), order = dataPositions(version);
  order.forEach((position, i) => {
    dark[position] = i < words.length * 8 ? words[i >>> 3] >>> 7 - (i & 7) & 1 : 0;
  });
  words.fill(0);
  let best;
  for (const mask of options.mask === void 0 ? [0, 1, 2, 3, 4, 5, 6, 7] : [options.mask]) {
    const trial = dark.slice(), test = MASKS[mask];
    if (!test) return null;
    for (let row = 0; row < size; row++) for (let column = 0; column < size; column++) {
      if (!reserved[row * size + column] && test(row, column)) trial[row * size + column] = trial[row * size + column] ^ 1;
    }
    format(size, trial, mask);
    const score = penalty(size, trial);
    if (!best || score < best.score) {
      best?.dark.fill(0);
      best = { mask, dark: trial, score };
    } else trial.fill(0);
  }
  dark.fill(0);
  return best ? { size, version, mask: best.mask, dark: best.dark } : null;
}

export { encodeQr, byteCapacity, MAX_VERSION };
