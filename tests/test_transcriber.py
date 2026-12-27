"""文字起こし係の、音のまとめ方と後片付けを確かめる。文字起こしそのものは偽物を使う。"""
import importlib.util
import json
import tempfile
import types
import unittest
from pathlib import Path

try:
    import numpy as np
except ImportError:
    np = None

if np:
    spec = importlib.util.spec_from_file_location("transcribe", Path(__file__).parents[1] / "voice/transcriber/transcribe.py")
    t = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(t)


@unittest.skipUnless(np, "numpy がない")
class TranscriberTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.home = self.root / "rec-1"
        self.home.mkdir()

    def speak(self, ms, who, seconds):
        (self.home / f"{ms:09d}-{who}.pcm").write_bytes(np.full(int(16000 * seconds), 1000, "<i2").tobytes())

    def test_groups(self):
        self.speak(1000, "7", 2)
        self.speak(4000, "7", 3)      # 1秒の間 → つなぐ
        self.speak(3500, "8", 1)      # 別の人
        self.speak(20000, "7", 1)     # 離れている
        self.speak(21500, "7", 27)    # つなぐと長すぎる
        self.speak(60000, "7", 0.1)   # 物音
        got = [(who, start, round(len(s) / 16000, 1)) for who, start, s in t.groups(self.home)]
        self.assertEqual(got, [("7", 1.0, 6.0), ("8", 3.5, 1.0), ("7", 20.0, 1.0), ("7", 21.5, 27.0)])

    def test_work(self):
        self.speak(1000, "7", 2)
        (self.home / "done").touch()
        self.assertEqual(t.waiting(self.root), [self.home])

        def transcribe(sound, **kw):
            part = types.SimpleNamespace
            return [part(start=0.5, text=" 青にします", no_speech_prob=0.1), part(start=1, text="ご視聴ありがとうございました。", no_speech_prob=0.1),
                    part(start=1, text="雑音", no_speech_prob=0.95)], None
        t.work(self.home, types.SimpleNamespace(transcribe=transcribe))
        self.assertEqual(json.loads((self.home / "transcript.json").read_text(encoding="utf-8")), {"parts": [{"start": 1.5, "who": "7", "text": "青にします"}]})
        self.assertEqual(list(self.home.glob("*.pcm")), [])
        self.assertEqual(t.waiting(self.root), [])

    def test_hours(self):
        self.assertEqual([t.allowed("1-6", h) for h in (0, 1, 5, 6)], [False, True, True, False])
        self.assertEqual([t.allowed("22-6", h) for h in (21, 23, 3, 6)], [False, True, True, False])
        self.assertTrue(t.allowed("", 12))


if __name__ == "__main__":
    unittest.main()
