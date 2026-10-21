"""Where the webcam is in a gaming stream.

The webcam is found by the one thing a webcam always has and a game almost never has: a straight
border that stays in the same place in every frame.

Runs against the code directly, with its own empty data folder."""
import os, shutil, subprocess, sys, tempfile
from pathlib import Path
os.environ["CLIPFORGE_DATA"] = tempfile.mkdtemp(prefix="pc-facecam-")
sys.path.insert(0, ".")
from studio import facecam, render
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

work = tempfile.mkdtemp(prefix="pc-facecam-work-")
FRAMES = "100"          # four seconds at 25 frames. Noise does not compress, so the picture stays small.
NOISE = "nullsrc=s=1280x720:r=25,noise=alls=24:allf=t"


def make(name, extra, where="0:0"):
    """A video with a moving background and one still box in it.

    The background is noise, which never repeats, so the only straight line that stays in the
    same place is the edge of the box."""
    path = os.path.join(work, name)
    subprocess.run(["ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", NOISE,
                    "-f", "lavfi", "-i", extra,
                    "-filter_complex", f"[0:v][1:v]overlay={where}[v]", "-map", "[v]",
                    "-frames:v", FRAMES,
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path], check=True)
    return path


try:
    # ---- a webcam in the top-left: a still, lit box
    cam = make("cam.mp4", "color=c=0xC08050:size=300x170:rate=25")
    box = facecam.detect(cam)
    check("a webcam in the top-left is found", (box or {}).get("corner"), "top-left")
    # the border lies between two pixels, so the box is a pixel short of the drawn one
    check("its size is right", abs((box or {}).get("w", 0) - 300) <= 1, True)
    check("its height is right", abs((box or {}).get("h", 0) - 170) <= 1, True)
    check("it is sure of it", (box or {}).get("conf"), "high")

    # ---- the same box in another corner
    cam_br = make("cam_br.mp4", "color=c=0xC08050:size=300x170:rate=25", where="980:500")
    box = facecam.detect(cam_br)
    check("a webcam in the bottom-right is found too", (box or {}).get("corner"), "bottom-right")
    check("its position is right", abs((box or {}).get("x", 0) - 980) <= 1, True)

    # ---- a video with no webcam in it: nothing that stays still, so nothing is found
    plain = os.path.join(work, "plain.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", NOISE, "-frames:v", FRAMES,
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", plain], check=True)
    check("a video with nothing still in it finds no webcam", (facecam.detect(plain) or {}).get("conf", "none"), "none")

    # ---- a file that cannot be read must not stop a job
    check("a file that cannot be read gives nothing, not an error",
          facecam.detect(os.path.join(work, "nope.mp4")), None)

    # ---- the job hands the webcam on to the render
    from studio import jobs
    job = {"source_path": cam}
    box = jobs._facecam(job)
    check("the job finds the webcam for its clips", bool(box), True)
    check("the job keeps it on the job", "facecam" in job, True)
    check("the box is the right size", abs(box[2] - 300) <= 1 and abs(box[3] - 170) <= 1, True)
    check("a job with no video finds no webcam", jobs._facecam({"source_path": os.path.join(work, "nope.mp4")}), None)
    auto = {"layout": "blur"}
    jobs._attach_facecam({"source_path": cam}, auto, path=cam, auto=True)
    check("finding a webcam switches the clip to stacked gameplay", auto.get("layout"), "gameplay")
    check("the webcam box is put on the clip", bool(auto.get("facecam")), True)
    many = {"id": "multi", "source_path": cam, "width": 1280, "height": 720, "clips": [
        {"id": "clip01", "layout": "blur"}, {"id": "clip02", "layout": "blur"}, {"id": "clip03", "layout": "zoom"}]}
    jobs._attach_facecam(many, many["clips"][0], path=cam)
    check("every clip of the video is stacked, not only the first",
          [c.get("layout") for c in many["clips"]], ["gameplay", "gameplay", "gameplay"])
    check("every clip got the same webcam box",
          all(c.get("facecam") == many["facecam"] for c in many["clips"]), True)
    kept = {"id": "clip99", "layout": "crop", "version": 1}
    jobk = {"id": "keep", "source_path": cam, "facecam": [0, 0, 300, 170], "clips": [kept]}
    jobs._attach_facecam(jobk, kept)
    check("re-making keeps the layout you picked", kept["layout"], "crop")
    check("the webcam is still there if you switch back to gameplay", bool(kept.get("facecam")), True)
    mixed = {"id": "mix", "clips": [
        {"id": "a", "layout": "blur", "version": 0},
        {"id": "b", "layout": "zoom", "version": 1}]}
    jobs._stamp_facecam(mixed, [0, 0, 100, 80], (1280, 720))
    check("a first-time clip still gets stacked when a webcam is found", mixed["clips"][0]["layout"], "gameplay")
    check("an already-made clip keeps zoom, blur, crop or gameplay", mixed["clips"][1]["layout"], "zoom")

    # ---- a webcam that is square and runs along one edge, not into a corner
    sq = make("cam_sq.mp4", "color=c=0xC08050:size=360x355:rate=25", where="920:165")
    box = facecam.detect(sq)
    check("a square webcam along an edge is found", (box or {}).get("corner"), "right")
    check("it starts where the picture starts", abs((box or {}).get("x", 0) - 920) <= 3, True)
    check("it is as tall as the picture", abs((box or {}).get("h", 0) - 355) <= 6, True)

    # ---- one frame goes to the AI, and its answer is measured again before it is used
    def say(looked, box=None):
        return lambda jpeg: {"looked": looked, "box": box}

    box = facecam.detect(sq, ask=say(True, (0.71, 0.22, 0.29, 0.44)))      # rough, as a model gives it
    check("the box the AI suggests is put onto the borders", abs((box or {}).get("x", 0) - 920) <= 3, True)
    check("a rough box is corrected to the picture's real size", abs((box or {}).get("h", 0) - 355) <= 6, True)
    check("it is still sure of it", (box or {}).get("conf"), "high")
    check("the AI saying there is no webcam is believed", facecam.detect(sq, ask=say(True, None)), None)
    box = facecam.detect(sq, ask=say(True, (0.02, 0.02, 0.06, 0.06)))      # a box on nothing at all
    check("a box that lands on nothing is thrown away and the search carries on",
          abs((box or {}).get("x", 0) - 920) <= 3, True)
    box = facecam.detect(sq, ask=say(False))                              # a model that only reads text
    check("a model that cannot look at pictures changes nothing", abs((box or {}).get("x", 0) - 920) <= 3, True)

    # ---- what the model's one line is turned into
    from unittest.mock import patch
    from studio import brain, ai as _ai
    with patch.object(_ai, "see", return_value=("CAME x=71% y=20% w=29% h=38%", 0, 0)):
        got = brain.look_for_facecam(b"jpeg")
    check("the box in the model's answer is read", [round(v, 2) for v in (got["box"] or ())],
          [0.71, 0.20, 0.29, 0.38])
    with patch.object(_ai, "see", return_value=("NO CAM", 0, 0)):
        check("'no cam' is read as no webcam", brain.look_for_facecam(b"jpeg"), {"looked": True, "box": None})
    with patch.object(_ai, "see", return_value=("I am a text model.", 0, 0)):
        check("an answer that is neither is not believed", brain.look_for_facecam(b"jpeg")["looked"], False)

    # ---- the layout: facecam on top, gameplay below
    f = render._filter("gameplay", 1920, [0, 0, 300, 170], 1280, 720)
    check("the webcam is cropped out of the source", "crop=300:170:0:0" in f, True)
    check("the two pictures are stacked, facecam on top", "vstack" in f, True)
    stacked = os.path.join(work, "stacked.mp4")
    p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", cam, "-t", "0.4",
                        "-filter_complex", f + "[v0]null[v]", "-map", "[v]", "-an", "-frames:v", "4",
                        stacked], capture_output=True, text=True)
    check("ffmpeg accepts the stacked filter", p.returncode, 0)
    check("the game is taken from beside the webcam, not the whole frame", "crop=980:720:300:0" in f, True)
    check("without a webcam the game simply fills the screen",
          "scale=1080:1920" in render._filter("gameplay", 1920, None) and "vstack" not in render._filter("gameplay", 1920, None), True)
    check("the layout is offered to the user", "gameplay" in render.LAYOUTS, True)
    check("the heading sits just below the facecam",
          render._hook_y("gameplay", 300, [0, 0, 300, 170]) == render._stack_heights(300, 170)[0] + 96, True)
    check("the webcam is always 30% of the height and the game 70%",
          render._stack_heights(300, 170) == render._stack_heights(363, 376) == (576, 1344), True)
    grown = render._fit_band([100, 100, 400, 100], 1920, 1080)
    check("a wide webcam box is grown in height to the band's shape, around its middle",
          grown[2] == 400 and grown[3] > 100 and abs((grown[0] + grown[2] / 2) - 300) <= 1, True)
    check("a grown box stays inside the video", render._fit_band([0, 0, 400, 100], 1920, 1080)[:2] == [0, 0], True)
    check("without a webcam the heading stays at the top", render._hook_y("crop", 300, None), 300)
    with patch.object(facecam, "detect", return_value={"x": 10, "y": 20, "w": 300, "h": 170, "conf": "low"}):
        got = jobs._facecam({"source_path": cam})
    check("a webcam the search is not fully sure of is still used", got, [10, 20, 300, 170])

    # ---- picture and sound start on the same second (not an earlier video keyframe)
    shifted = os.path.join(work, "shifted.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=640x360:r=25:d=2",
                    "-f", "lavfi", "-i", "color=c=white:s=640x360:r=25:d=2",
                    "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=4",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0,format=yuv420p[v]",
                    "-map", "[v]", "-map", "2:a", "-shortest",
                    "-c:v", "libx264", "-g", "250", "-keyint_min", "250", "-sc_threshold", "0",
                    "-c:a", "aac", "-pix_fmt", "yuv420p", shifted], check=True)
    sync_dir = os.path.join(work, "sync")
    os.mkdir(sync_dir)
    render.render_clip(Path(shifted), Path(sync_dir), "sync",
                       {"start": 2.2, "end": 3.5, "layout": "crop", "hook": "", "captions": False,
                        "style": "bounce", "highlight_words": []}, [], 640, 360)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", os.path.join(sync_dir, "sync.mp4"),
                          "-frames:v", "1", "-vf", "scale=16:16,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True)
    mean = sum(raw.stdout) / max(1, len(raw.stdout))
    check("the first picture is from the cut, not an earlier keyframe (audio would then play first)",
          mean > 180, True)

    # a file whose own clock does not start at 0 (a live piece, a downloaded stretch) is cut at the right second
    late = os.path.join(work, "late.ts")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", shifted, "-c", "copy", "-output_ts_offset", "3.5", late], check=True)
    render.render_clip(Path(late), Path(sync_dir), "late",
                       {"start": 2.2, "end": 3.5, "layout": "crop", "hook": "", "captions": False,
                        "style": "bounce", "highlight_words": []}, [], 640, 360)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", os.path.join(sync_dir, "late.mp4"),
                          "-frames:v", "1", "-vf", "scale=16:16,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True)
    check("a file that starts late on its own clock is still cut at the right second",
          sum(raw.stdout) / max(1, len(raw.stdout)) > 180, True)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time",
                            "-of", "csv=p=0", os.path.join(sync_dir, "late.mp4")], capture_output=True, text=True).stdout
    starts = [float(r.split(",")[1]) for r in probe.split() if "," in r]
    check("picture and sound of the clip start together", max(starts) - min(starts) < 0.1, True)
finally:
    shutil.rmtree(work, ignore_errors=True)      # the pictures are big; they must not be left behind

print("ALL PASSED" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
