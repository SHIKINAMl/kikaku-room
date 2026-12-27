// 音声の形をそろえる。DiscordのOpus（48kHz・ステレオ）→ 文字起こし用（16kHz・モノラル）
import { closeSync, openSync, writeSync } from "node:fs";
import OpusScript from "opusscript";

export const RATE = 16000;

/** 48kHzステレオの6つの値を平均して、16kHzモノラルの1つにする。 */
export function shrink(pcm) {
  const out = Buffer.alloc(Math.floor(pcm.length / 12) * 2);
  for (let n = 0; n < out.length / 2; n++) {
    let sum = 0;
    for (let k = 0; k < 6; k++) sum += pcm.readInt16LE(n * 12 + k * 2);
    out.writeInt16LE(Math.round(sum / 6), n * 2);
  }
  return out;
}

/** 1回分の発言を、1つのファイルに書く。名前は「開始ミリ秒-話した人.pcm」。 */
export class Speech {
  constructor(folder, user, startMs) {
    this.decoder = new OpusScript(48000, 2, OpusScript.Application.VOIP);
    this.file = openSync(`${folder}/${String(Math.max(0, startMs)).padStart(9, "0")}-${user}.pcm`, "a");
  }
  write(packet) {
    try {
      writeSync(this.file, shrink(this.decoder.decode(packet)));
    } catch (e) {
      // 壊れた小さなかたまりは飛ばす。録音全体は止めない
      this.broken = (this.broken ?? 0) + 1;
      if (this.broken === 1) console.warn("読めない音声を飛ばしました:", e.message);
    }
  }
  end() {
    closeSync(this.file);
    this.decoder.delete();
  }
}
