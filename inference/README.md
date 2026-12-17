# inference: the value-added calculation worker (#95)

A long-running worker that claims calculation runs from STZ, runs them through a plug-in, and posts the results back. SELDON is the first plug-in. It runs on CPU only.

It never connects to STZ's database. STZ builds each run's input as the user who asked for it, hands it over with the claim, and keeps the result and the provenance files. Design: `agentic_planning/095-seldon-beta/plan.md`.

| File | What |
|---|---|
| `runner.py` | Generic loop: claim → plug-in → post the result. It knows nothing about SELDON. |
| `stz_client.py` | The two calls to STZ's `/worker/` endpoints, with a token. |
| `plugins/__init__.py` | The registry: calculation name → plug-in class. |
| `plugins/base.py` | The plug-in interface and `Outcome`. |
| `plugins/seldon.py` | SELDON, based on Jack's notebook (`collab_scratch/SELDON_Roman_tests.ipynb`). |
| `requirements.in` / `.txt` | Top-level dependencies / what they resolved to (pinned). |

## Build

The image holds SELDON's code at a release tag and one weights config at a pinned Hugging Face revision. A new model means rebuilding with new arguments. Only the last layer changes, so the rebuild is quick.

```bash
# for this machine (Apple silicon: arm64)
docker build -t stz_inference:dev inference/

# a different model
docker build -t stz_inference:dev \
  --build-arg SELDON_MODEL_CONFIG=ModularSELDON_l6_b256_e256_o256_d256_elasticc_plus_jets_seldon_v1.3.0 \
  --build-arg SELDON_WEIGHTS_REVISION=<commit of jackobrien/seldon> \
  inference/
```

To publish for production, build both architectures (the server is amd64) and push to ghcr. The tag names what's inside: SELDON's code, the weights config, the weights revision and the plug-in version (`p2`), so a new image never overwrites a tag production uses. The `--annotation` links the package to this repo, so it shows on the repo's page (for a two-architecture image GitHub reads the top-level index, not the Dockerfile's `LABEL`):

```bash
docker buildx build --platform linux/amd64,linux/arm64 \
  -t ghcr.io/davecoulter/stz_inference:seldon-v1.3.0-v5-a779d75-p2 \
  -t ghcr.io/davecoulter/stz_inference:latest \
  --annotation "index:org.opencontainers.image.source=https://github.com/davecoulter/TSST_PZ" \
  --push inference/
```

## Run

The `inference` service in `docker/docker-compose.yml` runs it next to STZ. It's off unless turned on: add `COMPOSE_PROFILES=inference` (and `INFERENCE_TAG`, the image tag) to `docker/.env`. It needs:

| Variable | Value |
|---|---|
| `STZ_URL` | `http://web:8000`: STZ on the compose network, so traffic never leaves the host |
| `STZ_WORKER_TOKEN` | The token of STZ's `inference-worker` user (below) |
| `INFERENCE_CALCULATIONS` | `seldon` |
| `INFERENCE_CLAIM_LIMIT` | Runs per claim; `1` for now |
| `INFERENCE_IMAGE` | The image tag, recorded with every run |
| `SELDON_WARN_MIN_POINTS` | Optional. Below this many points a SELDON result carries a warning (default `5`) |
| `SELDON_EXTRA_BANDS` | Bands SELDON wasn't trained on, by sncosmo name, added from their filter curves. The image sets the 20 JWST NIRCam filters (a build argument of the same name). Results that use one are marked experimental |

The image needs no network at start: the weights and SELDON's filter curves are fetched at build.

**The worker's STZ account**, created once per deployment in STZ's admin:
1. Create a user `inference-worker` with an unusable password. It never logs into the site.
2. Add it to the group **Calculation Workers**, which migration `0016` creates with the `work_calculations` permission. Don't make it staff or a superuser.
3. Under **Auth Token → Tokens**, add a token for it, and put the key in `docker/.env` as `STZ_WORKER_TOKEN`. To revoke it, delete the token.

## Replay a run

Every run leaves `<run_id>.input.json` and `<run_id>.manifest.json` in STZ's job-logs folder (`JOB_LOGS_DIR`; on the host, `VOL_JOB_LOGS`), under `<calculation>/<YYYY-MM-DD>/`. The input file is exactly the document the worker received, and the manifest's `worker_version` names the image and model. To rerun a run offline, from its date folder:

```bash
docker run --rm --network none \
  -v "$PWD/<run_id>.input.json:/in.json:ro" \
  -e SELDON_EXTRA_BANDS= \
  ghcr.io/davecoulter/stz_inference:<tag from the manifest> \
  python -c "
import json
from plugins.seldon import SeldonPlugin
p = SeldonPlugin(); p.load()
o = p.run_one(json.load(open('/in.json')))
print(o.status, o.message)
print(json.dumps(o.result, indent=1))"
```

- `SELDON_EXTRA_BANDS=` (empty) matches runs by `seldon-plugin 1`, which had no extra bands. For `seldon-plugin 2` runs, drop that line so the image's default bands apply; the manifest lists them under `extra_bands`.
- The result should match the run's stored result exactly. It only can if the manifest's image tag still points at the same build: a tag can be moved, and `dev` is a local build.
- To try the same input on a newer model, use a newer image tag instead.

## Test

```bash
docker run --rm --network none stz_inference:dev python -m pytest -q tests
```

`tests/test_seldon.py` runs the real model on a small Roman light curve, so it checks the weights in the image too.

## SELDON's result

`class_probs` (12 classes, summing to 1), `redshift`, `forecast` (`zp` 27.5 and, per observed band, `mjd`/`flux`/`flux_err` on 100 points from 10 days before the first point to 10 after the last), `embedding` (the 6 latent means), `points_used`, `untrained_bands` (the bands used that SELDON wasn't trained on), `warnings`. Points in bands the model doesn't know are left out and listed in the manifest (`skipped_bands`).

## Adding a calculation

1. Write a plug-in (`plugins/<name>.py`, a subclass of `plugins.base.Plugin`) and add it to `REGISTRY`.
2. In STZ, add the name to `CalculationRun.Calculation` and its input kind to `CalculationService.CALCULATION_INPUT_KIND`. A new kind of data (host photometry, spectra) also needs a builder in `CalculationInputs.INPUT_KINDS`.
3. If its dependencies clash with SELDON's, give it its own image: the same runner and STZ client, with a different `REGISTRY` and requirements.
