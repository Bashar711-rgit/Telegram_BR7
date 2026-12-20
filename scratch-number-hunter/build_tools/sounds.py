"""Synthesised sound effects (16-bit mono WAV, 22050 Hz)."""
import io
import math
import struct
import wave

RATE = 22050


def _note(freq, dur, vol=0.5, shape="sine", decay=3.0):
    n = int(RATE * dur)
    out = []
    for i in range(n):
        t = i / RATE
        ph = 2 * math.pi * freq * t
        if shape == "square":
            v = 0.6 if math.sin(ph) >= 0 else -0.6
        elif shape == "tri":
            v = 2 / math.pi * math.asin(math.sin(ph))
        else:
            v = math.sin(ph) + 0.25 * math.sin(2 * ph)
        env = math.exp(-decay * t) * min(1, i / (RATE * 0.005)) * min(1, (n - i) / (RATE * 0.01))
        out.append(v * vol * env)
    return out


def _mix(parts):
    length = max(start + len(s) for start, s in parts)
    buf = [0.0] * length
    for start, s in parts:
        for i, v in enumerate(s):
            buf[start + i] += v
    return buf


def _seq(notes, shape="sine", vol=0.5, decay=3.0):
    parts, t = [], 0.0
    for f, d in notes:
        if f:
            parts.append((int(t * RATE), _note(f, d * 1.3, vol, shape, decay)))
        t += d
    return _mix(parts)


def _wav(samples):
    peak = max(1e-9, max(abs(s) for s in samples))
    k = 0.85 / peak if peak > 0.85 else 1.0
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, s * k)) * 32767)) for s in samples))
    return bio.getvalue(), len(samples)


C4, D4, E4, F4, G4, A4, B4 = 261.63, 293.66, 329.63, 349.23, 392.0, 440.0, 493.88
C5, D5, E5, F5, G5, A5 = 523.25, 587.33, 659.25, 698.46, 783.99, 880.0


def correct():
    return _wav(_seq([(E5, 0.09), (A5, 0.22)], "sine", 0.6, 6))


def wrong():
    return _wav(_seq([(196, 0.16), (147, 0.3)], "square", 0.35, 4))


def click():
    return _wav(_seq([(880, 0.04), (1320, 0.06)], "tri", 0.6, 25))


def win():
    return _wav(_seq([(C5, .12), (E5, .12), (G5, .12), (C5 * 2, .3), (G5, .12), (C5 * 2, .5)], "tri", 0.55, 2.2))


def lose():
    return _wav(_seq([(G4, .25), (F4, .25), (E4, .25), (D4, .25), (C4, .6)], "tri", 0.5, 1.8))


def music():
    beat = 0.25
    mel = [E5, G5, A5, G5, E5, D5, C5, D5, E5, E5, D5, None, D5, E5, G5, E5,
           A5, G5, E5, G5, A5, G5, E5, D5, C5, D5, E5, D5, C5, None, None, None]
    bass = [C4, None, G4 / 2 * 2, None, A4 / 2, None, F4 / 2 * 2, None] * 4
    m = _seq([(f, beat) for f in mel], "tri", 0.22, 5)
    b = _seq([(f / 2 if f else None, beat) for f in bass], "sine", 0.25, 3)
    total = int(len(mel) * beat * RATE)
    mixed = _mix([(0, m), (0, b)])[:total]
    return _wav(mixed)
