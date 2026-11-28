"""Instrumented video-processing services used by the EcoContinuum testbed."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import requests
from flask import Flask, Response, jsonify, request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest


ROLE = os.environ.get("SERVICE_ROLE", "gateway")
SAMPLE = Path(os.environ.get("VIDEO_INPUT", "/opt/ecocontinuum/sample.mp4"))
ANALYSIS_URL = os.environ.get("ANALYSIS_URL", "http://video-analysis:8080/process")
TRANSCODE_URL = os.environ.get("TRANSCODE_URL", "http://video-transcode:8080/process")
DOWNSTREAM_TIMEOUT = float(os.environ.get("DOWNSTREAM_TIMEOUT_SECONDS", "150"))
FFMPEG_THREADS = max(1, int(os.environ.get("FFMPEG_THREADS", "2")))

app = Flask(__name__)
REQUESTS = Counter(
    "ecocontinuum_service_requests_total",
    "Requests handled by a workload service.",
    ("role", "status"),
)
LATENCY = Histogram(
    "ecocontinuum_service_request_seconds",
    "End-to-end service request duration.",
    ("role",),
    buckets=(0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144),
)


def bounded_int(payload: dict, name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(payload.get(name, default))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < low or value > high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def analyze(payload: dict) -> dict:
    frame_count = bounded_int(payload, "analysis_frames", 48, 1, 240)
    capture = cv2.VideoCapture(str(SAMPLE))
    if not capture.isOpened():
        raise RuntimeError("cannot open the pre-staged video")
    edge_pixels = 0
    processed = 0
    try:
        while processed < frame_count:
            ok, frame = capture.read()
            if not ok:
                capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(gray, 80, 160)
            edge_pixels += int(cv2.countNonZero(edges))
            processed += 1
    finally:
        capture.release()
    return {"frames": processed, "edge_pixels": edge_pixels}


def transcode(payload: dict) -> dict:
    duration = bounded_int(payload, "clip_seconds", 8, 1, 12)
    preset = str(payload.get("preset", "medium"))
    if preset not in {"veryfast", "medium", "slow"}:
        raise ValueError("preset must be veryfast, medium, or slow")
    output_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as output:
            output_path = Path(output.name)
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(SAMPLE), "-t", str(duration), "-an",
            "-c:v", "libx264", "-preset", preset,
            "-threads", str(FFMPEG_THREADS), str(output_path),
        ]
        subprocess.run(command, check=True, timeout=120)
        return {"duration_seconds": duration, "output_bytes": output_path.stat().st_size}
    finally:
        if output_path is not None:
            output_path.unlink(missing_ok=True)


def downstream(url: str, payload: dict) -> dict:
    response = requests.post(url, json=payload, timeout=DOWNSTREAM_TIMEOUT)
    response.raise_for_status()
    return response.json()


def gateway(payload: dict) -> dict:
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=2) as executor:
        analysis_future = executor.submit(downstream, ANALYSIS_URL, payload)
        transcode_future = executor.submit(downstream, TRANSCODE_URL, payload)
        analysis_result = analysis_future.result()
        transcode_result = transcode_future.result()
    return {
        "request_id": str(payload.get("request_id", "unspecified")),
        "service_id": str(payload.get("service_id", "unspecified")),
        "analysis": analysis_result,
        "transcode": transcode_result,
        "pipeline_seconds": time.perf_counter() - started,
    }


HANDLERS = {"gateway": gateway, "analysis": analyze, "transcode": transcode}


@app.get("/healthz")
def healthz() -> Response:
    return jsonify({"status": "ok", "role": ROLE})


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


@app.post("/process")
def process() -> Response:
    started = time.perf_counter()
    status = "ok"
    try:
        if ROLE not in HANDLERS:
            raise RuntimeError(f"unsupported SERVICE_ROLE: {ROLE}")
        payload = request.get_json(silent=False) or {}
        result = HANDLERS[ROLE](payload)
        return jsonify({"role": ROLE, **result})
    except (ValueError, requests.RequestException, subprocess.SubprocessError, RuntimeError) as error:
        status = "error"
        return jsonify({"role": ROLE, "error": str(error)}), 503
    finally:
        LATENCY.labels(ROLE).observe(time.perf_counter() - started)
        REQUESTS.labels(ROLE, status).inc()
