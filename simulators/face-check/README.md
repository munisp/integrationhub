# Face-check simulator

A stand-in for the liveness service and the face-embedding service that NextGen's member face check calls (`server/routers/memberIdentity.ts`), so members on the dev platform (NextGen, the A&G demo) can reach Tier 3 end to end. Every answer carries `"simulation": true`. It is a test double for development only.

## What it really checks

On the one photo the portal sends, it checks that the image decodes, isn't too dark or blurred, and that OpenCV's face detector finds exactly one face filling enough of the frame. That's a face-presence check, not anti-spoofing: a photo of a photo would pass, and every answer says `spoofing_checked: false`. The "embedding" is a fixed-size vector made from the detected face crop, not a face-recognition model.

## Endpoints

- `POST /create_challenge` `{method}` (`active_blink`, `active_smile`, `active_head_movement`, `passive`) → `{challenge_id, method, instruction, expires_in: 60}`.
- `POST /respond_challenge/<id>` `{image: base64}` → `{passed, is_live, score, spoofing_detected: false, spoofing_checked: false, reason, checks}`. Each challenge answers once (409 after) and only within 60 seconds. `reason` on a fail is one of `too_dark`, `too_blurred`, `no_face_found`, `more_than_one_face`, `face_too_small`, `image_unreadable`, `challenge_expired`.
- `POST /represent` `{image_base64}` → `{embedding: [512 numbers], model: "SIM-face-crop-512", facial_area}`; 422 when there isn't exactly one face.
- `GET /health`.

## Settings

| Variable | Meaning |
|---|---|
| `FACE_SIM_MIN_FACE_SHARE` | Smallest face width as a share of the photo width. Default `0.18`. |
| `PORT` | Default 8080. |

No secrets.

## Run and test

```sh
pip install -r requirements.txt
python -m unittest discover -s tests     # 8 tests; set FACE_SIM_TEST_FACE=<photo with one face> to run the pass test
python server.py
```

## Deploy (newwave-dev)

`k8s/face-check-simulator.yaml` runs it in namespace `simulators` as `face-check-simulator` (image `localhost/face-check-simulator:f1`, built on america and imported into the kind nodes).

NextGen reaches it with `KYC_SERVICE_URL` and `DEEPFACE_SERVICE_URL` both set to `http://face-check-simulator.simulators.svc.cluster.local`.
