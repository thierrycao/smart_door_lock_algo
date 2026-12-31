"""Analyze the first ten face-recognition frames from a profiling device log."""
import argparse
import json
import math
import re
import statistics
from collections import defaultdict
from pathlib import Path


PIPE_RE = re.compile(r"\[PIPE\]\s+(?P<name>\S+)(?P<body>.*)")
FIELD_RE = re.compile(r"(?P<key>[A-Za-z0-9_]+)=(?P<value>-?\d+)")
MAX_FRAMES = 10
BIO_RECOGNIZED = 3
BIO_FACE = 1
BIO_RECOGNIZE = 2


def summarize(values):
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "mean": statistics.fmean(ordered),
        "p50": statistics.median(ordered),
        "p95": ordered[min(len(ordered) - 1, math.ceil(len(ordered) * .95) - 1)],
        "min": ordered[0],
        "max": ordered[-1],
    }


def _read_rows(path):
    sessions = defaultdict(lambda: {"begin": None, "frames": [], "end": None})
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        match = PIPE_RE.search(line)
        if not match:
            continue
        name = match.group("name")
        if name not in {"bio_begin", "bio_frame", "bio_end"}:
            continue
        row = {key: int(value) for key, value in FIELD_RE.findall(match.group("body"))}
        if "session" not in row or "request" not in row:
            continue
        key = (row["session"], row["request"])
        if name == "bio_begin":
            sessions[key]["begin"] = row
        elif name == "bio_frame":
            sessions[key]["frames"].append(row)
        else:
            sessions[key]["end"] = row
    return sessions


def analyze(path, max_frames=MAX_FRAMES):
    """Include only sessions explicitly identified as face recognition by begin.

    Missing/incomplete begin records cannot identify the action reliably and
    are excluded along with registration and other algorithms.
    """
    sessions = []
    for key, raw in _read_rows(path).items():
        begin = raw['begin'] or {}
        if begin.get('alg') != BIO_FACE or begin.get('action') != BIO_RECOGNIZE:
            continue
        frames = sorted(raw["frames"], key=lambda row: row.get("ordinal", row.get("frame", 0)))
        frames = frames[:max_frames]
        if not frames:
            continue
        previous = 0
        for index, row in enumerate(frames, 1):
            elapsed_us = row.get("elapsed_us", 0)
            row["index"] = index
            row["elapsed_ms"] = elapsed_us / 1000
            row["interval_ms"] = (elapsed_us - previous) / 1000
            previous = elapsed_us
        end = raw["end"] or {}
        success = end.get("outcome") == BIO_RECOGNIZED
        success_frame = end.get("frame") if success else None
        if success_frame is not None:
            matching = [row for row in frames if row.get("frame") == success_frame]
            if matching:
                success_frame = matching[0]["index"]
        sessions.append({
            "session": key[0],
            "request": key[1],
            "frames": frames,
            "success": success,
            "success_frame": success_frame,
            "end_elapsed_ms": end.get("elapsed_us", frames[-1].get("elapsed_us", 0)) / 1000,
            "outcome": end.get("outcome"),
        })

    by_index = defaultdict(lambda: {"interval_ms": [], "elapsed_ms": [], "usable": [], "matched": []})
    for session in sessions:
        for frame in session["frames"]:
            bucket = by_index[frame["index"]]
            bucket["interval_ms"].append(frame["interval_ms"])
            bucket["elapsed_ms"].append(frame["elapsed_ms"])
            bucket["usable"].append(frame.get("usable", 0))
            bucket["matched"].append(frame.get("matched", 0))

    frame_stats = {}
    for index in range(1, max_frames + 1):
        bucket = by_index[index]
        if bucket["interval_ms"]:
            frame_stats[str(index)] = {
                "interval_ms": summarize(bucket["interval_ms"]),
                "cumulative_ms": summarize(bucket["elapsed_ms"]),
                "usable_rate": statistics.fmean(bucket["usable"]),
                "matched_rate": statistics.fmean(bucket["matched"]),
            }

    success_latency = [s["end_elapsed_ms"] for s in sessions if s["success"]]
    success_frame = [s["success_frame"] for s in sessions if s["success_frame"] is not None]
    success_by_frame = {
        str(index): sum(1 for value in success_frame if value <= index) / len(sessions)
        for index in range(1, max_frames + 1)
    } if sessions else {}
    return {
        "max_frames": max_frames,
        "session_count": len(sessions),
        "success_count": sum(1 for s in sessions if s["success"]),
        "success_rate": (sum(1 for s in sessions if s["success"]) / len(sessions)) if sessions else 0,
        "success_latency_ms": summarize(success_latency),
        "success_frame": summarize(success_frame),
        "success_by_frame": success_by_frame,
        "frame_stats": frame_stats,
        "sessions": sessions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--max-frames", type=int, default=MAX_FRAMES)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 1 <= args.max_frames <= 100:
        parser.error("--max-frames must be between 1 and 100")
    result = analyze(args.log, args.max_frames)
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
