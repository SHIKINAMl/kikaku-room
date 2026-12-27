import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { test } from "node:test";
import OpusScript from "opusscript";
import { RATE, shrink, Speech } from "./audio.mjs";

test("48kHzステレオを16kHzモノラルにする", () => {
  const pcm = Buffer.alloc(24);
  [100, 200, 300, 400, 500, 600, -6, -6, -6, -6, -6, -6].forEach((v, n) => pcm.writeInt16LE(v, n * 2));
  const out = shrink(pcm);
  assert.deepEqual([out.length, out.readInt16LE(0), out.readInt16LE(2)], [4, 350, -6]);
});

test("Opusの音を、正しい高さと長さで残す", () => {
  const folder = mkdtempSync(`${tmpdir()}/rec-`);
  const encoder = new OpusScript(48000, 2, OpusScript.Application.VOIP);
  const speech = new Speech(folder, "42", 1500);
  for (let f = 0; f < 50; f++) {
    const pcm = Buffer.alloc(960 * 4);
    for (let n = 0; n < 960; n++) {
      const v = Math.round(8000 * Math.sin((2 * Math.PI * 440 * (f * 960 + n)) / 48000));
      pcm.writeInt16LE(v, n * 4);
      pcm.writeInt16LE(v, n * 4 + 2);
    }
    speech.write(Buffer.from(encoder.encode(pcm, 960)));
  }
  speech.write(Buffer.from([255, 255, 255])); // 壊れたもの
  speech.end();
  assert.deepEqual(readdirSync(folder), ["000001500-42.pcm"]);
  const out = readFileSync(`${folder}/000001500-42.pcm`);
  assert.ok(Math.abs(out.length / 2 - RATE) <= RATE * 0.1, `長さ ${out.length / 2}`);
  let cross = 0;
  for (let n = 1; n < RATE - 1; n++) cross += out.readInt16LE(n * 2 - 2) < 0 && out.readInt16LE(n * 2) >= 0;
  assert.ok(Math.abs(cross - 440) < 15, `高さ ${cross}Hz`);
});
