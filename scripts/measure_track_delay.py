#!/usr/bin/env python3
"""Measure where sharp attacks land in a stereo render, and how far they moved between two renders.

This is the proof tool for ``set_track_delay``. Track Delay is not applied to
individual-track exports, so the effect is measured in a Main render: the
reference track is hard-panned left and the test track hard-panned right (or
the other way round), both play the same click at known times, and each
channel of the render is measured on its own.

The attack of a hit is the first sample, inside a window around the time the
hit is expected, whose magnitude reaches ``threshold`` of that window's peak,
placed to a fraction of a sample by linear interpolation between that sample
and the one before it. The renders are compared hit by hit, so a constant
offset of the render start cancels, and a channel's shift is the median of its
per-hit shifts (their spread is reported too).

Standard library only, so it runs on a Mac that has nothing installed.

    measure_track_delay.py generate stimulus.wav
    measure_track_delay.py compare before.wav after.wav --test-channel right \\
        --expect-shift-ms -15 --tolerance-ms 0.2
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import struct
import sys
import wave
from pathlib import Path
from typing import Any

SAMPLE_RATE = 44100
# The stimulus: 16 clicks, one every beat at 120 bpm (0.5 s) from 1.0 s, so they fall on beats
# 2 to 17 when the clip starts at beat 0.
FIRST_HIT_S = 1.0
HIT_INTERVAL_S = 0.5
HIT_COUNT = 16
CLICK_HZ = 2000.0
CLICK_DECAY_S = 0.008
CLICK_LEVEL = 0.8

DEFAULT_THRESHOLD = 0.1
DEFAULT_TOLERANCE_MS = 0.2
# A hit whose window peak is below this is silence, not an attack.
MIN_PEAK = 0.02
WAVE_FORMAT_PCM = 1
WAVE_FORMAT_FLOAT = 3
WAVE_FORMAT_EXTENSIBLE = 0xFFFE
CHANNEL_NAMES = {"left": 0, "right": 1}


class MeasureError(Exception):
    """The audio could not be read or measured; the message says why."""


# ── reading and writing WAV ──────────────────────────────────────


def _riff_chunks(data: bytes):
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise MeasureError("not a RIFF/WAVE file")
    pos = 12
    while pos + 8 <= len(data):
        tag = data[pos : pos + 4]
        size = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        yield tag, data[pos + 8 : pos + 8 + size]
        pos += 8 + size + (size & 1)


def read_wav(path: str | Path) -> tuple[int, list[list[float]]]:
    """Read a PCM (16, 24, 32 bit) or float (32, 64 bit) WAV into (sample_rate, channels).

    Samples are floats in [-1, 1]; each channel is its own list.
    """
    data = Path(path).read_bytes()
    fmt = None
    pcm = None
    for tag, body in _riff_chunks(data):
        if tag == b"fmt ":
            fmt = struct.unpack("<HHIIHH", body[:16])
            if fmt[0] == WAVE_FORMAT_EXTENSIBLE and len(body) >= 26:
                fmt = (struct.unpack("<H", body[24:26])[0], *fmt[1:])
        elif tag == b"data":
            pcm = body
    if fmt is None or pcm is None:
        raise MeasureError("the WAV has no fmt or data chunk")
    tag, channels, rate, _byte_rate, block, bits = fmt
    width = bits // 8
    if tag not in (WAVE_FORMAT_PCM, WAVE_FORMAT_FLOAT) or width * channels != block:
        raise MeasureError(f"unsupported WAV format (tag {tag}, {bits} bit, {channels} channels)")
    frames = len(pcm) // block
    pcm = pcm[: frames * block]
    if tag == WAVE_FORMAT_FLOAT:
        if bits not in (32, 64):
            raise MeasureError(f"unsupported float width {bits}")
        values = list(struct.unpack(f"<{frames * channels}{'f' if bits == 32 else 'd'}", pcm))
    elif bits == 16:
        values = [v / 32768.0 for v in struct.unpack(f"<{frames * channels}h", pcm)]
    elif bits == 24:
        values = [
            int.from_bytes(pcm[i : i + 3], "little", signed=True) / 8388608.0
            for i in range(0, len(pcm), 3)
        ]
    elif bits == 32:
        values = [v / 2147483648.0 for v in struct.unpack(f"<{frames * channels}i", pcm)]
    else:
        raise MeasureError(f"unsupported PCM width {bits}")
    return rate, [values[c::channels] for c in range(channels)]


def write_wav(
    path: str | Path, rate: int, channels: list[list[float]], bits: int = 24
) -> None:
    """Write channels of floats in [-1, 1] as an integer PCM WAV (16 or 24 bit)."""
    if bits not in (16, 24):
        raise MeasureError("write_wav writes 16 or 24 bit PCM")
    scale = float(2 ** (bits - 1) - 1)
    frames = len(channels[0])
    out = bytearray()
    for i in range(frames):
        for channel in channels:
            v = max(-1.0, min(1.0, channel[i]))
            n = int(round(v * scale))
            out += n.to_bytes(bits // 8, "little", signed=True)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(len(channels))
        f.setsampwidth(bits // 8)
        f.setframerate(rate)
        f.writeframes(bytes(out))


# ── the stimulus ─────────────────────────────────────────────────


def click_times(
    first: float = FIRST_HIT_S, interval: float = HIT_INTERVAL_S, count: int = HIT_COUNT
) -> list[float]:
    """Where the hits are, in seconds from the start of the stimulus."""
    return [first + k * interval for k in range(count)]


def render_clicks(
    rate: int = SAMPLE_RATE,
    seconds: float = 10.0,
    hits: list[float] | None = None,
    offset_s: float = 0.0,
) -> list[float]:
    """A mono signal of sharp clicks (an instant start, a decaying 2 kHz tone) at ``hits``.

    ``offset_s`` shifts every click, to a fraction of a sample, which is how a
    synthetic render with a known track delay is made.
    """
    hits = click_times() if hits is None else hits
    out = [0.0] * int(round(seconds * rate))
    length = int(CLICK_DECAY_S * 8 * rate)
    for hit in hits:
        start = hit + offset_s
        first = int(math.floor(start * rate))
        for i in range(first, min(first + length + 2, len(out))):
            t = i / rate - start
            if t < 0:
                continue
            out[i] += CLICK_LEVEL * math.exp(-t / CLICK_DECAY_S) * math.sin(2 * math.pi * CLICK_HZ * t)
    return out


# ── measuring ────────────────────────────────────────────────────


def attack_time(
    samples: list[float],
    rate: int,
    centre_s: float,
    half_window_s: float,
    threshold: float = DEFAULT_THRESHOLD,
) -> float:
    """The time in seconds of the attack nearest ``centre_s``, or raise MeasureError.

    The window peak sets the level; the attack is the first sample at or above
    ``threshold`` of it, interpolated between that sample and the one before.
    """
    lo = max(0, int(round((centre_s - half_window_s) * rate)))
    hi = min(len(samples), int(round((centre_s + half_window_s) * rate)))
    if hi - lo < 2:
        raise MeasureError(f"the window around {centre_s:.3f} s lies outside the audio")
    peak = max(abs(x) for x in samples[lo:hi])
    if peak < MIN_PEAK:
        raise MeasureError(f"no attack near {centre_s:.3f} s (the peak there is {peak:.4f})")
    level = threshold * peak
    for i in range(lo, hi):
        if abs(samples[i]) >= level:
            before = abs(samples[i - 1]) if i > 0 else 0.0
            span = abs(samples[i]) - before
            fraction = (level - before) / span if span > 0 else 1.0
            return (i - 1 + fraction) / rate if i > 0 else i / rate
    raise MeasureError(f"no attack near {centre_s:.3f} s")


def attack_times(
    samples: list[float],
    rate: int,
    hits: list[float],
    half_window_s: float,
    threshold: float = DEFAULT_THRESHOLD,
) -> list[float]:
    """Every hit's attack time, in seconds, measured in its own window."""
    return [attack_time(samples, rate, h, half_window_s, threshold) for h in hits]


def _channel(channels: list[list[float]], which: str) -> list[float]:
    index = CHANNEL_NAMES.get(which)
    if index is None:
        raise MeasureError(f"channel must be 'left' or 'right' (got {which!r})")
    if index >= len(channels):
        raise MeasureError(f"the render has {len(channels)} channel(s); there is no {which}")
    return channels[index]


def _summary(shifts_ms: list[float]) -> dict[str, Any]:
    return {
        "median_ms": statistics.median(shifts_ms),
        "min_ms": min(shifts_ms),
        "max_ms": max(shifts_ms),
        "spread_ms": max(shifts_ms) - min(shifts_ms),
        "per_hit_ms": shifts_ms,
    }


def compare_renders(
    before: tuple[int, list[list[float]]],
    after: tuple[int, list[list[float]]],
    test_channel: str,
    hits: list[float],
    expect_shift_ms: float,
    tolerance_ms: float = DEFAULT_TOLERANCE_MS,
    half_window_s: float | None = None,
    threshold: float = DEFAULT_THRESHOLD,
) -> dict[str, Any]:
    """How far each channel's attacks moved from the first render to the second.

    The channel that is not ``test_channel`` is the reference and is expected
    to stay within ``tolerance_ms``. The test channel is expected to move by
    ``expect_shift_ms`` within ``tolerance_ms``. The reply carries the
    measured shifts and an ``ok`` verdict; nothing in it is copied from the
    request except the numbers asked about.
    """
    (rate_a, chans_a), (rate_b, chans_b) = before, after
    if rate_a != rate_b:
        raise MeasureError(f"the renders have different sample rates ({rate_a} and {rate_b})")
    if len(hits) < 2:
        raise MeasureError("measure at least two hits")
    if half_window_s is None:
        interval = min(b - a for a, b in zip(hits, hits[1:], strict=False))
        half_window_s = min(0.1, 0.45 * interval)
    ref_channel = "left" if test_channel == "right" else "right"
    out: dict[str, Any] = {
        "sample_rate": rate_a,
        "sample_ms": 1000.0 / rate_a,
        "tolerance_ms": tolerance_ms,
        "expect_shift_ms": expect_shift_ms,
        "test_channel": test_channel,
        "reference_channel": ref_channel,
        "hits": len(hits),
    }
    for role, name in (("test", test_channel), ("reference", ref_channel)):
        a = attack_times(_channel(chans_a, name), rate_a, hits, half_window_s, threshold)
        b = attack_times(_channel(chans_b, name), rate_b, hits, half_window_s, threshold)
        shifts = [(y - x) * 1000.0 for x, y in zip(a, b, strict=True)]
        out[role] = {
            **_summary(shifts),
            "attacks_before_s": a,
            "attacks_after_s": b,
        }
    test_error = out["test"]["median_ms"] - expect_shift_ms
    out["test"]["error_ms"] = test_error
    out["test"]["within_tolerance"] = abs(test_error) <= tolerance_ms and all(
        abs(s - expect_shift_ms) <= tolerance_ms for s in out["test"]["per_hit_ms"]
    )
    out["reference"]["within_tolerance"] = all(
        abs(s) <= tolerance_ms for s in out["reference"]["per_hit_ms"]
    )
    out["ok"] = bool(out["test"]["within_tolerance"] and out["reference"]["within_tolerance"])
    return out


def compare_files(
    before: str | Path,
    after: str | Path,
    test_channel: str,
    expect_shift_ms: float,
    tolerance_ms: float = DEFAULT_TOLERANCE_MS,
    hits: list[float] | None = None,
    start_offset_s: float = 0.0,
) -> dict[str, Any]:
    """compare_renders on two WAV files; ``start_offset_s`` is where the stimulus starts in them."""
    hits = [h + start_offset_s for h in (click_times() if hits is None else hits)]
    return compare_renders(
        read_wav(before), read_wav(after), test_channel, hits, expect_shift_ms, tolerance_ms
    )


# ── command line ─────────────────────────────────────────────────


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="write the mono click stimulus WAV")
    gen.add_argument("path")
    cmp_ = sub.add_parser("compare", help="measure how far attacks moved between two renders")
    cmp_.add_argument("before")
    cmp_.add_argument("after")
    cmp_.add_argument("--test-channel", choices=sorted(CHANNEL_NAMES), required=True)
    cmp_.add_argument("--expect-shift-ms", type=float, required=True)
    cmp_.add_argument("--tolerance-ms", type=float, default=DEFAULT_TOLERANCE_MS)
    cmp_.add_argument(
        "--start-offset-s", type=float, default=0.0, help="where the stimulus starts in the render"
    )
    args = parser.parse_args(argv)
    if args.command == "generate":
        write_wav(args.path, SAMPLE_RATE, [render_clicks()], bits=24)
        print(f"wrote {args.path}: {HIT_COUNT} clicks from {FIRST_HIT_S} s every {HIT_INTERVAL_S} s")
        return 0
    try:
        result = compare_files(
            args.before,
            args.after,
            args.test_channel,
            args.expect_shift_ms,
            args.tolerance_ms,
            start_offset_s=args.start_offset_s,
        )
    except MeasureError as e:
        print(f"MEASURE FAILED: {e}")
        return 2
    print(json.dumps(result, indent=2))
    if result["ok"]:
        print(
            f"TRACK DELAY MEASURED OK test shift {result['test']['median_ms']:+.3f} ms, "
            f"reference shift {result['reference']['median_ms']:+.3f} ms"
        )
        return 0
    print("TRACK DELAY NOT AS EXPECTED")
    return 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
