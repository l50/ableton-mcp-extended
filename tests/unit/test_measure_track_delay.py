"""The Track Delay measurement script, checked on synthetic audio with a known offset."""

import importlib.util
import os
import struct
import subprocess
import sys

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "measure_track_delay.py")
spec = importlib.util.spec_from_file_location("measure_track_delay", SCRIPT)
m = importlib.util.module_from_spec(spec)
sys.modules["measure_track_delay"] = m
spec.loader.exec_module(m)

RATE = m.SAMPLE_RATE
HITS = m.click_times()


def render(test_offset_ms=0.0, ref_offset_ms=0.0, test="right", lead_s=0.0):
    """A stereo 'Main render': the reference on one side, the test track on the other."""
    ref = m.render_clicks(RATE, 10.0, [h + lead_s for h in HITS], ref_offset_ms / 1000.0)
    tst = m.render_clicks(RATE, 10.0, [h + lead_s for h in HITS], test_offset_ms / 1000.0)
    return (RATE, [ref, tst] if test == "right" else [tst, ref])


def test_a_known_minus_15_ms_offset_is_measured_with_the_reference_unmoved():
    result = m.compare_renders(render(), render(test_offset_ms=-15.0), "right", HITS, -15.0)
    assert result["ok"] is True
    assert result["test"]["median_ms"] == pytest.approx(-15.0, abs=0.05)
    assert result["reference"]["median_ms"] == pytest.approx(0.0, abs=0.05)
    assert result["test"]["spread_ms"] < 0.05
    assert result["hits"] == len(HITS)


@pytest.mark.parametrize("offset_ms", [-23.0, -15.37, -0.5, 8.0, 15.0])
def test_other_offsets_including_a_fraction_of_a_sample_are_recovered(offset_ms):
    result = m.compare_renders(render(), render(test_offset_ms=offset_ms), "right", HITS, offset_ms)
    assert result["ok"] is True
    assert result["test"]["median_ms"] == pytest.approx(offset_ms, abs=0.05)


def test_a_wrong_expectation_fails_with_the_measured_error():
    result = m.compare_renders(render(), render(test_offset_ms=-10.0), "right", HITS, -15.0)
    assert result["ok"] is False
    assert result["test"]["within_tolerance"] is False
    assert result["test"]["error_ms"] == pytest.approx(5.0, abs=0.05)
    assert result["reference"]["within_tolerance"] is True


def test_a_moved_reference_fails_even_when_the_test_track_moved_as_expected():
    after = render(test_offset_ms=-15.0, ref_offset_ms=2.0)
    result = m.compare_renders(render(), after, "right", HITS, -15.0)
    assert result["test"]["within_tolerance"] is True
    assert result["reference"]["within_tolerance"] is False
    assert result["ok"] is False


def test_the_test_track_can_be_on_the_left():
    result = m.compare_renders(
        render(test="left"), render(test_offset_ms=-15.0, test="left"), "left", HITS, -15.0
    )
    assert result["ok"] is True
    assert result["reference_channel"] == "right"


def test_one_hit_that_did_not_move_fails_the_whole_measurement():
    after_ref = m.render_clicks(RATE, 10.0, HITS)
    moved = [h - 0.015 for h in HITS[:-1]] + [HITS[-1]]
    after_test = m.render_clicks(RATE, 10.0, moved)
    result = m.compare_renders(render(), (RATE, [after_ref, after_test]), "right", HITS, -15.0)
    assert result["test"]["median_ms"] == pytest.approx(-15.0, abs=0.05)
    assert result["test"]["within_tolerance"] is False
    assert result["ok"] is False


def test_a_render_start_offset_cancels_because_hits_are_compared_between_renders():
    result = m.compare_renders(
        render(lead_s=0.4), render(test_offset_ms=-15.0, lead_s=0.4), "right",
        [h + 0.4 for h in HITS], -15.0,
    )
    assert result["ok"] is True


def test_silence_where_a_hit_should_be_is_an_error_not_a_zero_shift():
    quiet = m.render_clicks(RATE, 10.0, HITS[:-1])
    with pytest.raises(m.MeasureError, match="no attack"):
        m.compare_renders((RATE, [quiet, quiet]), (RATE, [quiet, quiet]), "right", HITS, 0.0)


def test_a_hit_outside_the_audio_is_an_error():
    short = m.render_clicks(RATE, 3.0, [1.0])
    with pytest.raises(m.MeasureError, match="outside the audio"):
        m.compare_renders((RATE, [short, short]), (RATE, [short, short]), "right", [1.0, 50.0], 0.0)


def test_renders_at_different_sample_rates_are_refused():
    a, b = render(), render()
    with pytest.raises(m.MeasureError, match="sample rates"):
        m.compare_renders(a, (48000, b[1]), "right", HITS, 0.0)


def test_one_hit_is_not_enough_to_measure():
    with pytest.raises(m.MeasureError, match="at least two"):
        m.compare_renders(render(), render(), "right", HITS[:1], 0.0)


def test_a_mono_render_has_no_right_channel():
    mono = (RATE, [m.render_clicks(RATE, 10.0, HITS)])
    with pytest.raises(m.MeasureError, match="no right"):
        m.compare_renders(mono, mono, "right", HITS, 0.0)


def test_the_resolution_and_tolerance_are_reported_with_the_numbers():
    result = m.compare_renders(render(), render(test_offset_ms=-15.0), "right", HITS, -15.0)
    assert result["sample_ms"] == pytest.approx(1000.0 / 44100)
    assert result["tolerance_ms"] == m.DEFAULT_TOLERANCE_MS


@pytest.mark.parametrize("bits", [16, 24])
def test_wav_files_round_trip_and_are_measured_the_same(tmp_path, bits):
    before, after = tmp_path / "before.wav", tmp_path / "after.wav"
    m.write_wav(before, RATE, render()[1], bits=bits)
    m.write_wav(after, RATE, render(test_offset_ms=-15.0)[1], bits=bits)
    rate, channels = m.read_wav(before)
    assert rate == RATE and len(channels) == 2 and len(channels[0]) == RATE * 10
    result = m.compare_files(before, after, "right", -15.0)
    assert result["ok"] is True
    assert result["test"]["median_ms"] == pytest.approx(-15.0, abs=0.05)


def _float_wav(path, channels, bits):
    frames = len(channels[0])
    code = "f" if bits == 32 else "d"
    data = struct.pack(f"<{frames * len(channels)}{code}",
                       *[channels[c][i] for i in range(frames) for c in range(len(channels))])
    fmt = struct.pack("<HHIIHH", 3, len(channels), RATE, RATE * len(channels) * bits // 8,
                      len(channels) * bits // 8, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


@pytest.mark.parametrize("bits", [32, 64])
def test_float_wavs_are_read(tmp_path, bits):
    path = tmp_path / "f.wav"
    channels = render(test_offset_ms=-15.0)[1]
    _float_wav(path, channels, bits)
    rate, back = m.read_wav(path)
    assert rate == RATE
    assert back[1][44100 + 100] == pytest.approx(channels[1][44100 + 100], abs=1e-6)


def test_a_file_that_is_not_a_wav_is_refused(tmp_path):
    path = tmp_path / "x.wav"
    path.write_bytes(b"not audio at all, just text")
    with pytest.raises(m.MeasureError, match="RIFF"):
        m.read_wav(path)


def test_a_wav_without_data_is_refused(tmp_path):
    path = tmp_path / "x.wav"
    fmt = struct.pack("<HHIIHH", 1, 1, RATE, RATE * 2, 2, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    with pytest.raises(m.MeasureError, match="no fmt or data"):
        m.read_wav(path)


def test_an_unsupported_format_is_refused(tmp_path):
    path = tmp_path / "x.wav"
    fmt = struct.pack("<HHIIHH", 2, 1, RATE, RATE * 2, 2, 16)
    body = (b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", 4)
            + b"\x00" * 4)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    with pytest.raises(m.MeasureError, match="unsupported WAV format"):
        m.read_wav(path)


def test_write_wav_refuses_other_widths(tmp_path):
    with pytest.raises(m.MeasureError):
        m.write_wav(tmp_path / "x.wav", RATE, [[0.0]], bits=8)


def _run(*args):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)


def test_the_command_line_generates_the_stimulus_and_passes_a_correct_pair(tmp_path):
    stimulus = tmp_path / "stimulus.wav"
    assert _run("generate", str(stimulus)).returncode == 0
    rate, channels = m.read_wav(stimulus)
    assert rate == RATE and len(channels) == 1
    before, after = tmp_path / "b.wav", tmp_path / "a.wav"
    m.write_wav(before, RATE, render()[1])
    m.write_wav(after, RATE, render(test_offset_ms=-15.0)[1])
    ok = _run("compare", str(before), str(after), "--test-channel", "right", "--expect-shift-ms", "-15")
    assert ok.returncode == 0 and "TRACK DELAY MEASURED OK" in ok.stdout
    bad = _run("compare", str(before), str(after), "--test-channel", "right", "--expect-shift-ms", "-10")
    assert bad.returncode == 1 and "TRACK DELAY NOT AS EXPECTED" in bad.stdout
    assert "TRACK DELAY MEASURED OK" not in bad.stdout


def test_the_command_line_reports_unreadable_audio_plainly(tmp_path):
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"junk")
    out = _run("compare", str(junk), str(junk), "--test-channel", "left", "--expect-shift-ms", "0")
    assert out.returncode == 2 and "MEASURE FAILED" in out.stdout
