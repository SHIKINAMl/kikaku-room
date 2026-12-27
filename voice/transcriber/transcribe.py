"""文字起こし係。録音が終わったフォルダを見つけて文字にし、音声を消す。外に音声は送らない。"""
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

log = logging.getLogger("transcriber")
RATE = 16000
GAP, LONGEST = 2.0, 28.0   # 同じ人の発言は、2秒以内の間なら1つにまとめる（Whisperは30秒ずつ読むため）
# 無音や雑音のときに、Whisperが作ってしまいやすい文
GHOST = re.compile(r"^(ご視聴ありがとうございました|ご清聴ありがとうございました|チャンネル登録(を)?お願いします|字幕.{0,12}|おやすみなさい)[。!！]?$")


def allowed(hours: str, hour: int | None = None) -> bool:
    """「1-6」のような、動いてよい時間の中か。"""
    found = re.fullmatch(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*", hours)
    if not found:
        return True
    start, end = int(found[1]), int(found[2])
    hour = datetime.now(timezone(timedelta(hours=9))).hour if hour is None else hour
    return start <= hour < end if start <= end else hour >= start or hour < end


def groups(folder: Path) -> list[tuple[str, float, np.ndarray]]:
    """(話した人, 開始の秒, 音) の一覧。細かい発言をつなぐ。"""
    people: dict[str, list] = {}
    for path in sorted(folder.glob("*.pcm")):
        start, who = path.stem.split("-", 1)
        raw = path.read_bytes()
        sound = np.frombuffer(raw[:len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768
        if len(sound) < RATE * 0.3:   # 0.3秒より短いものは、物音とみなす
            continue
        start, mine = int(start) / 1000, people.setdefault(who, [])
        if mine:
            before, joined = mine[-1]
            gap = start - before - len(joined) / RATE
            if gap <= GAP and start + len(sound) / RATE - before <= LONGEST:
                mine[-1] = (before, np.concatenate([joined, np.zeros(int(max(gap, 0) * RATE), np.float32), sound]))
                continue
        mine.append((start, sound))
    return sorted(((who, start, sound) for who, items in people.items() for start, sound in items), key=lambda x: x[1])


def hear(model, sound) -> list[tuple[float, str]]:
    parts, _ = model.transcribe(sound, language="ja", beam_size=5, vad_filter=True, condition_on_previous_text=False)
    return [(p.start, p.text.strip()) for p in parts if p.text.strip() and p.no_speech_prob < 0.8 and not GHOST.match(p.text.strip())]


def work(folder: Path, model) -> None:
    found = []
    for path in folder.glob("audio.*"):   # 音声メモ
        found += [{"start": at, "text": text} for at, text in hear(model, str(path))]
    for who, start, sound in groups(folder):
        found += [{"start": round(start + at, 1), "who": who, "text": text} for at, text in hear(model, sound)]
    part = folder / "transcript.part"
    part.write_text(json.dumps({"parts": found}, ensure_ascii=False), encoding="utf-8")
    for path in [*folder.glob("*.pcm"), *folder.glob("audio.*")]:
        path.unlink()
    part.rename(folder / "transcript.json")


def waiting(root: Path) -> list[Path]:
    return sorted((p.parent for p in root.glob("*/done") if not any((p.parent / x).exists() for x in ("transcript.json", "transcript.failed.json", "failed"))),
                  key=lambda p: (p / "done").stat().st_mtime)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    root, name, hours, model, used = Path(os.environ.get("VOICE_DIR", "/voice")), os.environ.get("VOICE_MODEL") or "small", os.environ.get("VOICE_HOURS", ""), None, 0.0
    log.info("文字起こし係が待っています（%s）", name)
    while True:
        for folder in waiting(root) if allowed(hours) else []:
            if model is None:
                from faster_whisper import WhisperModel
                model = WhisperModel(name, device="auto", compute_type="int8", download_root="/models")
            began = time.time()
            try:
                work(folder, model)
                log.info("%s を文字にしました（%.0f秒）", folder.name, time.time() - began)
            except Exception:
                log.exception("%s を文字にできませんでした。音声は残しています", folder.name)
                (folder / "failed").touch()
                (folder / "error.txt").write_text("文字起こしに失敗しました。管理者が「room logs」で確かめてください。音声は残っています。", encoding="utf-8")
            used = time.time()
        if model and time.time() - used > 600:   # 使っていない間は、メモリを空ける
            model = None
        time.sleep(10)


if __name__ == "__main__":
    main()
