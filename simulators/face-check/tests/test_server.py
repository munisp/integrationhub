"""Run: python -m unittest discover -s tests (needs opencv-python-headless + numpy)."""
import base64
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

FACE_IMAGE = os.environ.get("FACE_SIM_TEST_FACE")  # optional: a photo with one face, to test a pass


def jpeg_b64(img) -> str:
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode()


class FaceSimTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def challenge(self, method="active_blink"):
        code, d = self.post("/create_challenge", {"method": method})
        self.assertEqual(code, 200)
        self.assertTrue(d["simulation"])
        return d["challenge_id"]

    def test_challenge_has_instruction(self):
        code, d = self.post("/create_challenge", {"method": "active_smile"})
        self.assertEqual(code, 200)
        self.assertIn("smile", d["instruction"])

    def test_unknown_method_refused(self):
        self.assertEqual(self.post("/create_challenge", {"method": "wink"})[0], 400)

    def test_frame_without_face_fails(self):
        noise = np.random.default_rng(1).integers(60, 200, (480, 640, 3), dtype=np.uint8)
        code, d = self.post(f"/respond_challenge/{self.challenge()}", {"image": jpeg_b64(noise)})
        self.assertEqual(code, 200)
        self.assertIs(d["passed"], False)
        self.assertEqual(d["reason"], "no_face_found")
        self.assertIs(d["spoofing_checked"], False)

    def test_dark_frame_fails(self):
        dark = np.full((480, 640, 3), 5, dtype=np.uint8)
        _, d = self.post(f"/respond_challenge/{self.challenge()}", {"image": jpeg_b64(dark)})
        self.assertEqual(d["reason"], "too_dark")

    def test_unreadable_image_fails(self):
        _, d = self.post(f"/respond_challenge/{self.challenge()}", {"image": "bm90IGFuIGltYWdl"})
        self.assertIs(d["passed"], False)
        self.assertEqual(d["reason"], "image_unreadable")

    def test_challenge_is_single_use_and_known(self):
        cid = self.challenge()
        img = jpeg_b64(np.full((100, 100, 3), 128, dtype=np.uint8))
        self.post(f"/respond_challenge/{cid}", {"image": img})
        self.assertEqual(self.post(f"/respond_challenge/{cid}", {"image": img})[0], 409)
        self.assertEqual(self.post("/respond_challenge/SIMCH-nope", {"image": img})[0], 404)

    def test_represent_needs_a_face(self):
        blank = np.full((480, 640, 3), 128, dtype=np.uint8)
        self.assertEqual(self.post("/represent", {"image_base64": jpeg_b64(blank)})[0], 422)

    @unittest.skipUnless(FACE_IMAGE, "set FACE_SIM_TEST_FACE to a photo with one face")
    def test_one_face_passes_and_embeds(self):
        img = cv2.imread(FACE_IMAGE)
        _, d = self.post(f"/respond_challenge/{self.challenge()}", {"image": jpeg_b64(img)})
        self.assertIs(d["passed"], True, d)
        self.assertGreater(d["score"], 0.6)
        code, e = self.post("/represent", {"image_base64": jpeg_b64(img)})
        self.assertEqual(code, 200)
        self.assertEqual(len(e["embedding"]), 512)
        _, e2 = self.post("/represent", {"image_base64": jpeg_b64(img)})
        self.assertEqual(e["embedding"], e2["embedding"])


if __name__ == "__main__":
    unittest.main()
