"""Tests for ab/clips_schneiden.py: broken files and interrupted runs. Needs ffmpeg.

Usage: python ab/tests/test_clips_schneiden.py
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import clips_schneiden
import ton_einfuegen

PICTURE = ["-f", "lavfi", "-i", "testsrc=s=160x120:r=10:d=8", "-pix_fmt", "yuv420p"]
SOUND_ONLY = ["-f", "lavfi", "-i", "sine=d=8", "-c:a", "aac"]


def make(path, args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(path)], check=True)


def run(folder, out, *more):
    """Runs main() on folders or files, with all output below out. Returns what it printed."""
    text = io.StringIO()
    with mock.patch.object(clips_schneiden, "CLIPS", out / "clips"), \
            mock.patch.object(clips_schneiden, "JSON_DATEI", out / "clips.json"), \
            mock.patch.object(sys, "argv", ["clips_schneiden.py", str(folder), *map(str, more)]), \
            contextlib.redirect_stdout(text):
        clips_schneiden.main()
    return text.getvalue()


def listed(out):
    return json.loads((out / "clips.json").read_text(encoding="utf-8"))


def check_output(out, sources):
    """clips.json lists clips of exactly these sources, and exactly the files on disk."""
    clips = json.loads((out / "clips.json").read_text(encoding="utf-8"))
    assert {c["quelle"] for c in clips} == sources, clips
    assert {p.name for p in (out / "clips").iterdir()} == {f"{c['id']}.mp4" for c in clips}
    assert {p.name for p in out.iterdir()} == {"clips", "clips.json"}
    return clips


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    videos = tmp / "videos"
    videos.mkdir()
    make(videos / "a.mp4", PICTURE)
    make(videos / "b.mp4", SOUND_ONLY)
    make(videos / "c.mp4", PICTURE)
    cut = clips_schneiden.clip_schneiden

    out = tmp / "skipped"
    out.mkdir()
    printed = run(videos, out)
    assert printed.count("Uebersprungen") == 1 and "Uebersprungen b.mp4" in printed, printed
    clips = check_output(out, {"a.mp4", "c.mp4"})
    assert clips == sorted(clips, key=lambda c: c["id"])
    print("A file without a picture is skipped, the others are cut and listed.")

    before = (out / "clips.json").read_bytes()
    assert "Fertig: 0 neue Clips" in run(videos, out)
    assert (out / "clips.json").read_bytes() == before
    print("A second run changes nothing.")

    def stop_at_c(video, *args):
        if video.name == "c.mp4":
            raise KeyboardInterrupt
        cut(video, *args)

    out = tmp / "stopped"
    out.mkdir()
    with mock.patch.object(clips_schneiden, "clip_schneiden", stop_at_c):
        try:
            run(videos, out)
        except KeyboardInterrupt:
            pass
        else:
            raise AssertionError("Ctrl+C must stop the run")
    check_output(out, {"a.mp4"})
    print("Ctrl+C keeps the finished clips in clips.json.")

    def half_written(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"half")
        raise subprocess.CalledProcessError(1, cmd)

    target = tmp / "clip.mp4"
    with mock.patch.object(clips_schneiden.subprocess, "run", half_written):
        try:
            cut(videos / "a.mp4", 0.0, 3.0, target)
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("a failed cut must be reported")
    assert {p.name for p in tmp.iterdir()} == {"videos", "skipped", "stopped"}
    print("A half-written clip is removed.")

    # A link must add only its own video, never earlier downloads that happen
    # to lie in ab/quellen/. subprocess.run is faked: no real download.
    quellen = tmp / "quellen"
    quellen.mkdir()
    (quellen / "old1.mp4").write_bytes(b"old")
    (quellen / "old2.mp4").write_bytes(b"old")

    def fake_download(cmd, **kwargs):
        assert cmd[0] == "yt-dlp" and "after_move:filepath" in cmd, cmd
        url = cmd[-1]
        if "broken" in url:
            raise subprocess.CalledProcessError(1, cmd)
        if "missing-tool" in url:
            raise FileNotFoundError("yt-dlp")
        name = "already.mp4" if "already" in url else "new.mp4"
        target = quellen / name
        target.write_bytes(b"video")  # for "already" the file was there before
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{target}\n", stderr="")

    fehler = io.StringIO()
    with mock.patch.object(clips_schneiden, "QUELLEN", quellen), \
            mock.patch.object(clips_schneiden.subprocess, "run", fake_download), \
            contextlib.redirect_stderr(fehler), contextlib.redirect_stdout(io.StringIO()):
        got = clips_schneiden.quellen_sammeln(["https://example.com/v"])
        assert [p.name for p in got] == ["new.mp4"], got

        (quellen / "already.mp4").write_bytes(b"video")
        got = clips_schneiden.quellen_sammeln(["https://example.com/already"])
        assert [p.name for p in got] == ["already.mp4"], got

        # A failed download and a missing yt-dlp print one line each and do
        # not stop the other inputs from being processed.
        got = clips_schneiden.quellen_sammeln(
            ["https://example.com/broken", "https://example.com/missing-tool",
             str(videos / "a.mp4")])
        assert [p.name for p in got] == ["a.mp4"], got
    assert "Download fehlgeschlagen: https://example.com/broken" in fehler.getvalue(), fehler.getvalue()
    assert "yt-dlp nicht gefunden" in fehler.getvalue(), fehler.getvalue()
    print("A link adds only its own video; a failed or missing download is skipped.")

# Different videos that share a file name (one/video.mp4, two/video.mp4, ...).
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    for name, source in (("one", "testsrc"), ("two", "testsrc2"), ("three", "smptebars")):
        (tmp / name).mkdir()
        make(tmp / name / "video.mp4", ["-f", "lavfi", "-i", f"{source}=s=160x120:r=10:d=3", "-pix_fmt", "yuv420p"])
    one, two, three = tmp / "one", tmp / "two", tmp / "three"
    old_id = clips_schneiden.clip_id("video.mp4", 0.0)

    out = tmp / "apart"
    out.mkdir()
    run(one, out)
    assert [c["id"] for c in listed(out)] == [old_id]
    assert "gleicher Dateiname" in run(two, out)
    run(three, out)
    assert len({c["id"] for c in check_output(out, {"video.mp4"})}) == 3
    before = (out / "clips.json").read_bytes()
    shutil.copytree(two, tmp / "moved")
    for again in (one, two, three, tmp / "moved"):
        assert "Fertig: 0 neue Clips" in run(again, out), again
    here = os.getcwd()
    os.chdir(tmp)  # Windows has no relative path from one drive to another.
    try:
        assert "Fertig: 0 neue Clips" in run(Path("one") / "video.mp4", out)
    finally:
        os.chdir(here)
    assert (out / "clips.json").read_bytes() == before
    print("Equal file names give separate clips; a rerun or a moved folder adds nothing.")

    out = tmp / "together"
    out.mkdir()
    assert "Fertig: 2 neue Clips" in run(one, out, two)
    assert "Fertig: 0 neue Clips" in run(one, out, two)
    print("Both folders in one call give both clips.")

    # clips.json written before "inhalt" existed: ids stay, nothing is added.
    out = tmp / "old-list"
    out.mkdir()
    run(one, out)
    old = [{k: v for k, v in c.items() if k != "inhalt"} for c in listed(out)]
    (out / "clips.json").write_text(json.dumps(old), encoding="utf-8")
    printed = run(one, out)
    assert "Fertig: 0 neue Clips" in printed and "umbenennen" in printed, printed
    assert [c["id"] for c in listed(out)] == [old_id]
    assert "Fertig: 1 neue Clips" in run(two, out)
    print("An old clips.json keeps its ids.")

    # ton_einfuegen.py finds sources by name only: it must not use the sound of another video.
    (out / "quellen" / "fremd").mkdir(parents=True)
    shutil.copy(two / "video.mp4", out / "quellen" / "fremd")
    text = io.StringIO()
    with mock.patch.object(ton_einfuegen, "AB", out), \
            mock.patch.object(ton_einfuegen, "hat_ton", lambda path: False), \
            contextlib.redirect_stdout(text):
        ton_einfuegen.main()
    assert text.getvalue().count("anderes Video mit gleichem Namen") == 1, text.getvalue()
    assert old_id in text.getvalue(), text.getvalue()
    print("ton_einfuegen.py warns about a source that only has the same name.")

print("All checks passed.")
