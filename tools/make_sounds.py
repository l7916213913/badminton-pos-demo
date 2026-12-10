"""產生掃碼提示音（通用的收銀機掃描嗶聲）。想換成網路上下載的音效，直接覆蓋 web/sounds/ 裡同名的 wav 檔即可。"""
import math
import struct
import wave
from pathlib import Path

RATE = 44100
OUT = Path(__file__).resolve().parent.parent / "web" / "sounds"


def tone(freq, ms, volume=0.6, square=False):
    n = int(RATE * ms / 1000)
    fade = int(RATE * 0.004)
    out = []
    for i in range(n):
        s = math.sin(2 * math.pi * freq * i / RATE)
        if square:
            s = 0.6 if s >= 0 else -0.6
        env = min(1, i / fade, (n - i) / fade)
        out.append(s * volume * env)
    return out


def silence(ms):
    return [0.0] * int(RATE * ms / 1000)


def save(name, samples):
    OUT.mkdir(parents=True, exist_ok=True)
    with wave.open(str(OUT / name), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, s)) * 32767)) for s in samples))


save("ok.wav", tone(2700, 90))                                                   # 成功：短促高音「嗶」
save("dup.wav", tone(2200, 60) + silence(60) + tone(2200, 60))                   # 重複：兩聲短嗶
save("error.wav", tone(420, 160, 0.5, True) + silence(70) + tone(330, 220, 0.5, True))   # 錯誤：低音雙響
print("sounds written to", OUT)
