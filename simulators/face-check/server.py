"""Face-check simulator (dev only).

Stands in for the liveness service (POST /create_challenge, POST /respond_challenge/<id>) and the
face-embedding service (POST /represent) that nextgen-insr's member face check calls
(server/routers/memberIdentity.ts). Every answer carries "simulation": true.

What is really checked, on the one frame the portal sends: the image decodes, is not too dark or
blurred, and OpenCV's face detector finds exactly one face that fills enough of the frame. That is a
face-presence check, not anti-spoofing: a photo of a photo would pass, and the response says so.
The embedding is a deterministic vector from the detected face crop, not a face-recognition model.
"""
import base64
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

CHALLENGE_TTL_S = 60
MIN_FACE_SHARE = float(os.environ.get("FACE_SIM_MIN_FACE_SHARE", "0.18"))  # face width / frame width
MIN_BRIGHTNESS = 40.0
MIN_SHARPNESS = 20.0  # variance of the Laplacian
MAX_BODY = 15_000_000
INSTRUCTIONS = {
    "active_blink": "Look at the camera and blink twice",
    "active_smile": "Look at the camera and smile",
    "active_head_movement": "Look at the camera, then turn your head slowly to the left",
    "passive": "Look straight at the camera",
}
NOTE = ("Simulated check: one frame, face presence and image quality only. "
        "No anti-spoofing is done, so this proves nothing about a real person.")

_detector = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
_challenges: dict = {}
_lock = threading.Lock()


def decode_image(b64: str):
    if not isinstance(b64, str) or not b64:
        return None
    if b64.startswith("data:") and "," in b64:
        b64 = b64.split(",", 1)[1]
    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception:
        return None
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    return img


def find_faces(img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    min_side = max(40, int(min(h, w) * 0.1))
    faces = _detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(min_side, min_side))
    return gray, [tuple(int(v) for v in f) for f in faces]


def assess(img) -> dict:
    gray, faces = find_faces(img)
    h, w = gray.shape
    brightness = float(gray.mean())
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    checks = {"faces_found": len(faces), "brightness": round(brightness, 1), "sharpness": round(sharpness, 1)}
    reason = None
    if brightness < MIN_BRIGHTNESS:
        reason = "too_dark"
    elif sharpness < MIN_SHARPNESS:
        reason = "too_blurred"
    elif len(faces) == 0:
        reason = "no_face_found"
    elif len(faces) > 1:
        reason = "more_than_one_face"
    else:
        share = faces[0][2] / float(w)
        checks["face_share"] = round(share, 2)
        if share < MIN_FACE_SHARE:
            reason = "face_too_small"
    passed = reason is None
    score = 0.0
    if passed:
        share = checks["face_share"]
        score = round(min(0.99, 0.6 + 0.2 * min(1.0, share / 0.4) + 0.19 * min(1.0, sharpness / 200.0)), 2)
    return {"passed": passed, "reason": reason, "score": score, "checks": checks, "faces": faces, "gray": gray}


def embedding_from(gray, face) -> list:
    x, y, fw, fh = face
    crop = cv2.resize(gray[y:y + fh, x:x + fw], (16, 32), interpolation=cv2.INTER_AREA).astype(np.float64).ravel()
    crop = (crop - crop.mean()) / (crop.std() or 1.0)
    crop = crop / (np.linalg.norm(crop) or 1.0)
    return [round(float(v), 6) for v in crop]


def prune(now: float):
    for cid in [c for c, v in _challenges.items() if v["expires"] < now - 600]:
        _challenges.pop(cid, None)


class Handler(BaseHTTPRequestHandler):
    server_version = "face-check-sim/1"

    def log_message(self, fmt, *args):
        print(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "path": self.path, "msg": fmt % args}), flush=True)

    def send(self, code: int, body: dict):
        data = json.dumps(dict(body, simulation=True)).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return None
        try:
            return json.loads(self.rfile.read(n))
        except Exception:
            return None

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"status": "ok"})
        self.send(404, {"error": "not_found"})

    def do_POST(self):
        b = self.body()
        if b is None or not isinstance(b, dict):
            return self.send(400, {"error": "bad_request", "message": "JSON body required"})
        if self.path == "/create_challenge":
            method = b.get("method") or "active_blink"
            if method not in INSTRUCTIONS:
                return self.send(400, {"error": "bad_request", "message": "unknown method"})
            cid = "SIMCH-" + secrets.token_hex(12)
            now = time.time()
            with _lock:
                prune(now)
                _challenges[cid] = {"method": method, "expires": now + CHALLENGE_TTL_S, "used": False}
            return self.send(200, {"challenge_id": cid, "method": method, "instruction": INSTRUCTIONS[method],
                                   "expires_in": CHALLENGE_TTL_S})
        if self.path.startswith("/respond_challenge/"):
            cid = self.path[len("/respond_challenge/"):]
            now = time.time()
            with _lock:
                ch = _challenges.get(cid)
                if not ch:
                    return self.send(404, {"error": "unknown_challenge"})
                if ch["used"]:
                    return self.send(409, {"error": "challenge_already_used"})
                ch["used"] = True
            if ch["expires"] < now:
                return self.send(200, {"passed": False, "is_live": False, "score": 0, "spoofing_detected": False,
                                       "reason": "challenge_expired", "note": NOTE})
            img = decode_image(b.get("image"))
            if img is None:
                return self.send(200, {"passed": False, "is_live": False, "score": 0, "spoofing_detected": False,
                                       "reason": "image_unreadable", "note": NOTE})
            r = assess(img)
            return self.send(200, {"passed": r["passed"], "is_live": r["passed"], "score": r["score"],
                                   "liveness_score": r["score"], "spoofing_detected": False,
                                   "spoofing_checked": False, "reason": r["reason"], "checks": r["checks"],
                                   "method": ch["method"], "note": NOTE})
        if self.path == "/represent":
            img = decode_image(b.get("image_base64") or b.get("img") or "")
            if img is None:
                return self.send(400, {"error": "image_unreadable"})
            r = assess(img)
            if len(r["faces"]) != 1:
                return self.send(422, {"error": "face_not_found" if not r["faces"] else "more_than_one_face"})
            return self.send(200, {"embedding": embedding_from(r["gray"], r["faces"][0]), "model": "SIM-face-crop-512",
                                   "facial_area": dict(zip("xywh", r["faces"][0])), "note": NOTE})
        self.send(404, {"error": "not_found"})


def main():
    port = int(os.environ.get("PORT", "8080"))
    print(json.dumps({"msg": "face-check simulator listening", "port": port}), flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
