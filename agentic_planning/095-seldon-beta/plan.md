# 095: SELDON beta, and a framework for value-added calculations

- **Issue:** #95
- **Branch:** `95-seldon-beta`
- **Status:** Draft

## Why
The Roman Telescope Data Rally is live. Roman RAPID alerts reach STZ as candidates through a separate Kafka app, and the team wants model results on them now. [SELDON](https://github.com/skai-institute/seldon) (weights: [jackobrien/seldon](https://huggingface.co/jackobrien/seldon)) is a neural-ODE light-curve model. From one light curve it returns a model curve with uncertainty, class probabilities, a redshift estimate and a latent embedding.

SELDON can't run inside STZ. It needs Python 3.12 and PyTorch, and the web image is Python 3.8 with a brittle dependency chain. So this work builds the general machinery first, with SELDON as its first user:
- a separate worker image
- the extraction of a transient's data as the requesting user
- a way to start runs and hand them to a worker
- a stored result with full provenance

Later calculations (RAIL or Prospector on host photometry, JJTC on spectra) should need only a worker plug-in and one entry in STZ. Batch processing and a queue (diffpype, #74) should fit later without changing the contract.

This ships **before** #86 (group visibility). When #86 lands, runs follow the transient's visibility rule (see "Visibility").

## Scope

| # | Deliverable | Notes |
|---|---|---|
| 1 | **`CalculationRun` model** + migration `0016` | The thin row. See "Data model". Registered in the Django admin, so a superuser can find and delete a run. |
| 2 | **Worker identity** | The custom permission `work_calculations` (in `Meta.permissions`) and the group "Calculation Workers", both created in the migration (Django otherwise creates permission rows only after migrations run, as in #86's `mutate_tns_metadata`). The `inference-worker` user and its DRF token are created by hand in the admin at deploy time: users and secrets don't belong in migrations. |
| 3 | **Usable-points filter** in `PhotometryService` | One shared function. It returns the usable points, each with its effective zero point and flags, plus the dropped points with reasons. See "Usable points". Used by the input builder **and** the three existing light-curve plots. |
| 4 | **Fix: light-curve plots that return a 500** | Found by rendering all three plots for every transient (see the Log, part 1). The 4 Roman transients with redshift −99 (#71's display side): NaN absolute-magnitude axis, fixed by `usable_redshift`. A transient with fluxes but no magnitudes: empty axis range, fixed by `_mag_axis_range` in the detail and summary plots. Also: the upper-limit source could carry NaN, now finite values only. Approved by Dave (2026-12-16). #71's ingest side stays in #71. |
| 5 | **Input kinds** and the `transient_lightcurve` builder | A small registry in STZ: each calculation declares an input kind, and each input kind is a function that builds an input document. The beta has one. See "Input document". |
| 6 | **Run service** (`YSE_App/data/CalculationService.py`) | Create a run with locking and cache reuse; claim with leases; accept results; pick the run to show a viewer. See "Lifecycle" and "Visibility". |
| 7 | **Worker endpoints** under `/worker/` | Two DRF views, **not** in the `/api/` router, accepting only `TokenAuthentication` plus `work_calculations`: `POST /worker/claim/` and `POST /worker/runs/<run_id>/result/`. See "Worker contract". |
| 8 | **Provenance store** | STZ writes `job_logs/<calculation>/<YYYY-MM-DD>/<run_id>.input.json` when a run is created, and `<run_id>.manifest.json` when its result arrives. It's a mounted folder like `ghost_logs`. See "Provenance". |
| 9 | **The `inference` worker** (`inference/` at the repo root) | A generic runner plus a plug-in registry and the SELDON plug-in. Dockerfile with pinned requirements, SELDON code at `v1.3.0`, and the weights built in as the last layer (model config folder and Hugging Face revision as build arguments). CPU only. Built locally and pushed to `ghcr.io/davecoulter/stz_inference`. See "Worker". |
| 10 | **Compose service `inference`** | In `docker/docker-compose.yml`, on `tsst_net`, reaching STZ at `http://web:8000`. Env: the STZ URL, the token, and which calculations it serves. `docker/docker-compose.dev.yml` gets an optional bind mount of a local SELDON clone. |
| 11 | **Modeling tab** on the transient detail page | A "Run SELDON (beta)" button, a status line polled while a run is active, and a server-built Bokeh fragment: forecast over photometry, a radar plot of class probabilities, the top 3 classes, the redshift, run info, and a **beta** label. See "Display". |
| 12 | **Page views** | Plain Django views with `login_required` (like `lightcurveplot_*`): start a run, run status, the Modeling fragment. |
| 13 | **Tests** | See "Verification". |
| 14 | **Docs and deploy notes** | `docker/README.md`: the inference service, building and pushing the image, creating the worker token. Pinning the test database to `test_YSE` in `local_test_settings.py` (Dave's local setup) goes in "6. Tests". |

**Out of scope** (recorded here so they fit the design later):
- An admin action to queue a batch ("Queue SELDON run" on a filtered transient list), and downloading a batch's results as a zip of result, input and manifest per run. The `batch` field and the claim `limit` are in from day one, so neither needs a schema change.
- A dropdown of earlier runs, and an "evolution" view: SELDON re-run on each growing prefix of the light curve, cycled. The plug-in could return it from one batched call.
- The latent-space plot (dropped entirely for now). When it returns: the training set's embeddings from Jack, versioned with the weights, as the reference population.
- Overlaying forecasts on the main light-curve plot.
- A "wake up" ping from STZ to the worker. Polling every few seconds is enough.
- A read-only API viewset for runs. Runs are deliberately not in the public API (see "API parity").
- Upgrading Django to 6.0 / Python to 3.12 (its own issue). Its task framework defines `@task`/`enqueue`, but a real queue still needs a third-party backend, and tasks run inside the Django project, while our worker must stay a separate image.
- Several worker images. The design allows it (workers claim by calculation name). One image for now.
- A provenance or audit database. The per-run manifest is shaped so it can be loaded into tables later.

## Design notes

### Data model
`CalculationRun` (`YSE_App/models/calculation_models.py`):

| Field | Type | Notes |
|---|---|---|
| `run_id` | `UUIDField`, unique | The handle used everywhere: worker calls, file names, the manifest. |
| `transient` | FK `Transient`, `CASCADE` | Runs hang off a transient, even for future host calculations (the host is reached through the transient). |
| `calculation` | `CharField` + `TextChoices` | `seldon` for now. Each choice maps to an input kind in code. |
| `status` | `CharField` + `TextChoices` | `READY`, `RUNNING`, `SUCCESSFUL`, `FAILED`, named as in Django 6's task framework, so a later move is a rename-free swap. |
| `input_fingerprint` | `CharField(64)`, indexed | SHA-256 of the canonical input document (below). |
| `version` | `CharField`, blank | What produced it, as the worker reports: plug-in version, SELDON code tag, model config folder, weights revision, image tag. Filled on claim. |
| `batch` | `UUIDField`, null, indexed | Groups runs queued together (later). |
| `input_point_ids` | `JSONField` | The `TransientPhotData` ids the input used, for the viewer check in "Visibility" without reading files. |
| `lease_until`, `lease_token` | `DateTimeField`, `UUIDField`, null | Set on claim. A result must carry the current token. |
| `attempts` | `PositiveSmallIntegerField` | Incremented on each claim. Capped at 3. |
| `message` | `TextField`, blank | Error or skip reason, shown on the page. |
| `result` | `JSONField`, null | Unstructured while the team iterates with Jack. |
| `started`, `finished` | `DateTimeField` | `BaseModel` adds `created_by` (the requester), `created_date`, `modified_by` (ends as the worker) and `modified_date`. |

Native options used: `TextChoices`, `JSONField` (Django 4.0 on MySQL 8), `select_for_update(skip_locked=True)`, groups and permissions for the worker role, DRF `TokenAuthentication` (`rest_framework.authtoken` is already installed), and the admin for inspection and deletion.

### Usable points
`PhotometryService.usable_points(photdata_qs)` returns `(kept, dropped)`. Each kept point carries its effective zero point and any flag. Each dropped point carries a reason. Rules, in order:

1. Drop: neither flux nor magnitude; flux without flux error; flux error ≤ 0.
2. Zero point for points with flux:
   1. it has one: use it;
   2. positive flux **and** a magnitude: derive `zp = mag + 2.5·log10(flux)`, flag `zp_derived`;
   3. the other points of the same photometry set and band share exactly one zero point: use it, flag `zp_inferred`;
   4. otherwise drop: "no zero point; fix the data".
3. **Negative fluxes are kept.** They are valid forced-photometry measurements, and SELDON no longer clips them.

Counts on the 2026-12-15 production restore (8,901 points): 291 with neither flux nor magnitude, 182 with flux but no error, 69 with error ≤ 0, and 1,235 with flux but no zero point (which the detail plot silently assumed to be 27.5; the summary and flux plots skipped them).

The existing plots use the same function: the detail plot stops assuming 27.5, and all three take a derived or inferred zero point for upper limits. **This changes what the main light-curve plots show** for points without a zero point. That's intended, but it's visible. (A different marker for flagged points is left to the Modeling tab.)

### Input document
Built by STZ, as the **requesting user**, through `PhotometryService.GetAuthorizedTransientPhotData_ByUser_ByTransient(user, transient_id)` and then `usable_points`. On `master` that applies today's group rule (ungrouped photometry or the user's own groups). When #86 lands, the rule inside changes and this code doesn't. The worker never connects to the database.

```json
{
  "schema_version": 1,
  "input_kind": "transient_lightcurve",
  "transient": {"name": "AT2026amqu", "ra": 0.0, "dec": 0.0, "redshift": null},
  "points": {
    "id":         [101, 102],
    "mjd":        [61316.408, 61316.412],
    "band":       ["F062", "F106"],
    "instrument": ["WFI", "WFI"],
    "flux":       [171.03, 218.54],
    "flux_err":   [40.33, 47.64],
    "zp":         [31.4, 31.4],
    "zp_flag":    [null, null]
  },
  "dropped": [{"id": 103, "reason": "no zero point; fix the data"}]
}
```

- Points are in STZ's own units. Converting to SELDON's format is the plug-in's job, so a model change never needs an STZ deploy.
- `id` is the `TransientPhotData` id. It's what lets "Visibility" check whether a viewer can still see every point a run used.
- **Fingerprint:** SHA-256 of the canonical JSON (sorted keys, points sorted by `mjd` then `id`) of `schema_version`, `input_kind` and `points`. The same data gives the same fingerprint for any user.

### Lifecycle
1. **Start** (the button): in `transaction.atomic()`, lock the transient row (`select_for_update()`). MySQL has no conditional unique constraint, so the lock serializes the check. Build the requester's input and fingerprint. Then:
   - a run of this calculation for this transient is `READY`/`RUNNING`: return it, and everyone watches the same job;
   - a `SUCCESSFUL` run has the same fingerprint and the current version: return it (cache hit);
   - otherwise create a `READY` run and write `<run_id>.input.json`.
   - No usable points: create no run, and the page says why. SELDON accepts as few as 1 point (Jack, 2026-12-16), so short light curves still run; see the warning below.
2. **Claim** (worker): STZ selects up to `limit` runs that are `READY`, or `RUNNING` with an expired lease, for the calculations the worker serves, using `select_for_update(skip_locked=True)`. Two workers never get the same run. Each claimed run gets `RUNNING`, `lease_until = now + 10 min`, `attempts += 1` and `started`. A run whose lease expires after its 3rd attempt becomes `FAILED` ("worker did not finish after 3 attempts"), so a light curve that crashes the worker can't loop forever. Expired leases are checked on each claim, so nothing has to run on a schedule.
3. **Result** (worker): accepted only for a `RUNNING` run whose lease is current. A late or duplicate post is refused with 409, so retries are safe. On success: `SUCCESSFUL`, `result`, `version`, `finished`, and the manifest is written. On failure: `FAILED` with `message`.
4. **Page polling:** while the viewer's run is `READY`/`RUNNING`, the page asks the status view every 3 s, then loads the fragment.

### Worker contract
Both endpoints require the `inference-worker` token and `work_calculations`. Anyone else gets 401 or 403.

- `POST /worker/claim/` with `{"calculations": ["seldon"], "limit": 1, "worker": {"version": {...}, "host": "..."}}` returns `[{"run_id", "calculation", "lease_until", "input": {...}}]`. The list is empty when there's no work. The input comes with the claim, which saves a round trip.
- `POST /worker/runs/<run_id>/result/` with `{"status": "SUCCESSFUL"|"FAILED", "result": {...}, "message": "", "manifest": {...}}` returns 200, or 409 if the run's lease isn't current.

### Worker
`inference/`, a Python 3.12 image:
- **`runner.py`** (generic, no SELDON or PyTorch imports): loads the plug-ins named in `INFERENCE_CALCULATIONS` through the registry and calls each `load()` once. Then it loops: claim; for each run, call the plug-in and post the result; with no work, sleep 2 s, backing off to 10 s; stop cleanly on SIGTERM. A plug-in exception becomes a `FAILED` result with the traceback summary in `message`. If STZ can't be reached, it backs off and retries, and the lease protects the run.
- **Plug-in interface:** a class with `name`, `version`, `load()` and `run(inputs: list[dict]) -> list[(result, manifest_extra)]`. It takes a list, so batches use one model call. The registry is a plain dict in `inference/plugins/__init__.py`, with no auto-discovery.
- **SELDON plug-in** (`inference/plugins/seldon.py`), based on Jack's notebook `collab_scratch/SELDON_Roman_tests.ipynb`:
  - `load()`: `load_model` with `setup_from_data = False` (no training files), CPU, `eval()`.
  - Per input:
    - band → `experiment.model.embedder.band_embedding.bandpass[band.lower()]`, where an unknown band drops the point and records it in the manifest;
    - `flux` and `flux_err` × `10**(-0.4*(zp - 27.5))`;
    - `time` = MJD as float.
  - `run_model(flux, flux_error, time, band_idx)` with lists of lists; the optional arguments stay `None`.
  - **Few points:** below `SELDON_WARN_MIN_POINTS` (default 5, from SELDON's old `min_points`; a setting, so it's easy to change) the run still happens, and the result carries `warnings: ["too few points for a useful fit"]`, which the page shows next to the plots.
  - **Result v1** (expected to change with Jack):
    - `class_probs` `{name: p}`, using `experiment.class_map`;
    - `redshift`;
    - `forecast` as `{"zp": 27.5, "bands": {band: {"mjd": [], "flux": [], "flux_err": []}}}` over the data's span ±10 days, **in MJD**, so the page can overlay it;
    - `embedding` (the 6 values of `z_mean`, stored but not shown).
- **Image:** `python:3.12-slim`, CPU PyTorch wheels, the rest of `collab_scratch/SELDON_environment.yaml` through pip, without the astroconda channel. Versions are pinned to whatever resolves at the first build (Jack's file pins nothing). `seldon_core` is installed from git at `v1.3.0` (the code base). The weights are chosen by two build arguments: `SELDON_MODEL_CONFIG`, the Hugging Face folder (each folder is a config with its own weights; the notebook uses `ModularSELDON_l6_b256_e256_o256_d256_elasticc_version_5_seldon_v1.3.0`), and `SELDON_WEIGHTS_REVISION`, the pinned revision. They're fetched as the last layer, so moving to Jack's next model is a rebuild in seconds. Jack is actively training new models, so expect this often. The image tag names the code tag, the config and the revision.
- **Lint:** CI's `ruff check .` targets py38. `inference/ruff.toml` extends the root config with `target-version = "py312"`, so the worker code isn't checked against 3.8 syntax. No per-file-ignores are added.

### Provenance
- `<run_id>.input.json`: the exact input document, written by STZ at creation. Re-running at time t_N means: this input plus the same image. No database snapshot is needed, and the database is mutable (#68 overwrites, #94 deletes, #86 hides).
- `<run_id>.manifest.json`, written by STZ when the result arrives. It contains:
  - `schema_version`, `run_id`, `calculation`, `transient`, `requested_by`, `input_fingerprint`, and the version of the STZ code that built the input;
  - the worker's versions (plug-in, SELDON code tag, model config, weights revision, image tag) and its host;
  - timings, attempts and status;
  - the plug-in's extras (dropped bands, point counts).
  
  The keys are flat and named like future columns.
- STZ writes both files, so the worker is stateless and needs no volume.

### Visibility
For a viewer, the Modeling tab builds the viewer's own input document (one query) and shows:
1. a `SUCCESSFUL` run with the **same fingerprint**: shown. If a newer version of the calculation exists (any `SUCCESSFUL` run with a different `version` finished later), add "Newer model available: re-run".
2. otherwise, the latest `SUCCESSFUL` run whose point ids are **all still visible** to the viewer: shown, with "New data since this run: re-run".
3. otherwise, no run is shown, only the button. This happens when the run used a point the viewer can't see now.

So users who see the same data share runs; a user with different visibility gets their own run; removing someone's access hides runs built on that data from them; and deleting a run in the admin removes it for everyone on refresh. The input and manifest files stay on disk. If the data was sensitive, delete them too.

Who may act: any logged-in user may start a run and see results. The page views use `login_required`. Note that on `master` the API's default permission lets anonymous users read, so nothing here relies on it. Batches (later): superusers. When #86 lands, the page and views use its `@transient_access`, and runs follow the transient's rule.

### Display
A new **Modeling** tab, next to "Detailed Photometry". It contains the button, the status line, and a fragment loaded with `$.get` like the existing plots: `modeling_fragment/<transient_id>`. The fragment is built in Python with Bokeh 2.4.2, which is already on the page:
- **Forecast:** the viewer's usable points converted to zp 27.5 (circles; flagged zero points use another marker), and per band, the model curve with a shaded ±1σ band. Band colours follow the existing plots.
- **Radar:** class probabilities as a filled `patch` on hidden x/y axes (vertex = p·(cos θ, sin θ)), with spokes, rings at 0.2-1.0 and class labels. Bokeh 2.4.2 has no polar axes; this needs no new library. The display idea is from Justin's notebook (`collab_scratch/Roman_SELDON_parquet_confusion_matrix_fixed.ipynb`).
- The top 3 classes with probabilities, the redshift, when the run happened, the model version, any warnings (e.g. too few points), and the tout lines from "Visibility".

### API parity
`CalculationRun` is **not** exposed in the public API (`/api/`), on purpose: general users act through the page, and bulk work goes through the admin (later). The two worker endpoints are DRF views outside the router, callable only with the worker token. If bulk scripts need runs later, a read-only viewset can be added then.

### Merging with #86
- #86 has migrations `0016`-`0020`, and this adds `0016`, so whichever merges second renames its migrations or adds a merge migration. This ships first, so #86 adjusts.
- #86's plan gets a row: runs and the Modeling views follow the transient rule, and the input builder picks up #86's photometry rule through `PhotometryService` automatically.
- Token auth for workers is recorded on #17 (comment of 2026-12-16).

## Acceptance criteria
- [x] A logged-in user presses "Run SELDON (beta)" on a Roman transient in the local stack. Within a minute the Modeling tab shows the forecast over the photometry, the radar, the top 3 classes and the redshift.
- [x] Pressing again with unchanged data creates no new run. Two users pressing at once share one run.
- [x] Adding a photometry point shows the earlier run with "New data since this run: re-run". A run built on a point the viewer can't see is not shown to them.
- [x] Stopping the worker mid-run, then restarting it, finishes the run (the lease expires and it is re-claimed). After 3 failed attempts the run is `FAILED` with a message.
- [x] The worker endpoints refuse anonymous users (401) and logged-in users without `work_calculations` (403). They don't appear under `/api/`.
- [x] Each run has `<run_id>.input.json` and `<run_id>.manifest.json` in `job_logs/`, and re-running the input through the same image reproduces the result's structure.
- [x] `lightcurveplot_detail` renders for every Roman transient (no 500). The usable-points rules have unit tests for each case.
- [x] `ruff check .` passes, and `ruff.toml`'s per-file-ignores did not grow.
- [ ] The `inference` image is pushed to ghcr, runs from `docker/docker-compose.yml`, and is deployed to production with the release.
- [x] The migration ships in the PR. The PR states that runs are not exposed in the public API.

## Verification
- Unit tests (`YSE_App/test_calculations.py`, `--settings=YSE_PZ.local_test_settings`):
  - each usable-points rule;
  - the fingerprint is stable and independent of the user;
  - start: reuse an active run, cache hit, too few points;
  - claim: `limit`, calculation filter, lease expiry back to `READY`, the attempt cap gives `FAILED`;
  - a result from an expired lease is refused;
  - worker auth (401/403);
  - the three visibility cases;
  - the Modeling fragment renders with a stored result;
  - the detail plot renders for a Roman-shaped fixture with negative fluxes.
  
  Concurrent starts are tested with `TransactionTestCase` and two threads.
- Worker tests (`inference/tests/`, pytest in the image): the SELDON conversion (zero-point scaling, band lookup, unknown bands dropped) against a stub model, and the runner loop against a fake STZ.
- Manual, local stack on `YSE_SELDON`: the full loop on the 13 Roman transients; stopping the worker mid-run; the Modeling tab in the browser; the files in `job_logs/`.
- Production: after deploy, run SELDON on one Roman transient and check the manifest.

## Open questions
1. Whether `class_map` and the forecast call in v1.3.0 match Jack's notebook exactly. Confirm with Jack while building the plug-in.

## Deploy
Production, after the PR merges. Image: `ghcr.io/davecoulter/stz_inference:seldon-v1.3.0-v5-a779d75-p2` (amd64 and arm64, public).
1. On the server: `git pull` on `master`, then back up the database.
2. `docker compose exec web python3 manage.py migrate` (Dave). It applies `0016_calculationrun`: the table, the `work_calculations` permission and the "Calculation Workers" group.
3. The worker's account, with no password at all:
   ```bash
   docker compose exec web python3 manage.py shell -c "from django.contrib.auth.models import User, Group; u, _ = User.objects.get_or_create(username='inference-worker'); u.set_unusable_password(); u.is_staff = False; u.save(); u.groups.add(Group.objects.get(name='Calculation Workers'))"
   ```
   Then, in the admin, **Auth Token → Tokens → Add token** for `inference-worker`.
4. `docker/.env`: `COMPOSE_PROFILES=inference`, `INFERENCE_TAG=seldon-v1.3.0-v5-a779d75-p2`, `STZ_WORKER_TOKEN=<the key>`, and `VOL_JOB_LOGS=<host folder>`. Create that folder first, writable by `WEB_UID`/`WEB_GID` (a folder Docker creates is owned by root). `settings.ini`: add the `[calculations]` section from `public_settings.ini`.
5. `docker compose pull inference && docker compose up -d`. **`web` restarts too,** because it reads `.env` and `.env` changed: a few seconds' blip.
6. Check: `docker compose logs inference` ends with "serving seldon from http://web:8000". Run SELDON on one Roman transient from its Modeling tab, and look at its manifest under `job_logs/seldon/<date>/`.

**To turn it off:** remove `inference` from `COMPOSE_PROFILES` and `docker compose stop inference`. The tab still works; new runs stay "ready" until a worker comes back.

## Log
- **2026-12-14:** Issue #95 opened. The branch is from `master`. #86 is paused until this ships. Prod restored locally into the `YSE_SELDON` schema; one folder, switching schemas through `DATABASE_NAME` in `settings.ini`.
- **2026-12-16 (planning session with Dave):** the design above. Key choices and why:
  - **Pull with leases rather than push:** after comparing them, Dave chose stability. Pull loses no run when the worker restarts, needs one network direction, and absorbs load spikes. Push would hold jobs in memory and needs a callback that can fail.
  - **Input in STZ, conversion in the worker:** STZ owns the data rules. Model changes stay in the worker image.
  - **Provenance as files, not tables:** a full provenance layer would be its own project. The manifest is shaped for a later load.
  - **No Django 6 upgrade:** see Out of scope.
  - **Token for a least-privilege service user,** not a password for an admin: revocable, no website login, and it's #17's direction (comment posted on #17).
  - **The usable-points filter fixes the existing plots too:** approved by Dave, so the Roman points plot.
  - **The latent plot is dropped for now.**
- **2026-12-16 (Jack, via Dave):** `v1.3.0` is the code base; each Hugging Face folder is a different config with its own weights, all changing quickly. So the config folder and the revision are build arguments recorded in every run. SELDON accepts as few as 1 point, but warns that few points give nothing useful: the warning threshold is a plug-in setting (default 5).
- **2026-12-16:** Changed while writing the plan: two worker endpoints, not three (the claim returns the input). STZ, not the worker, writes the provenance files, so the worker needs no volume.
- **2026-12-16 (part 1 build):**
  - **The real cause of the missing Roman plots was #71, not bad points.** Rendering the detail plot for all 337 transients with photometry found 5 failures. 4 were the Roman transients with redshift −99: `cosmo.distmod(-99)` is NaN, and Bokeh refuses to serialize it. The 5th (`jets_12577_e1_61323_207`, fluxes but no magnitudes) failed on `np.min` of an empty array. The summary plot had the same empty-array failure for 2 transients, which already failed before this change.
  - **Shared helpers, no copies:** `common/utilities.py` gained `COSMO`, `is_usable_redshift`, `usable_redshift` (transient, then host spec-z, then host photo-z; finite and above 0) and `absolute_mag_offset`. The detail plot, the candidate SED and the `DL`/`distmod` template filters use them. The candidate SED's own `_transient_host_z` is gone; it now also uses the transient's own redshift first. The filters show a dash for an unusable redshift.
  - **Absolute magnitudes now include −2.5·log10(1+z)** (Dave): M = m − (μ − 2.5·log10(1+z)). The detail plot's axis lacked it; the candidate SED already had it.
  - **Detail plot:** only usable points, ordered by `-modified_date` then `id`, so its separately-queried arrays line up. Object arrays, so an unusable value stays None. Finite upper limits only, in both the arrays and the plotted source.
  - **After:** all three plots render for all 337 transients. 180 unit tests pass (16 new in `test_usable_points.py`). Ruff passes.
  - **Colours (Jack's question):** plots use each band's `disp_color`/`disp_symbol`, else cycle an 8-colour fallback in the order bands appear. None of the WFI or NIRCam bands have one set, so a Roman band's colour changes from transient to transient. Proposed fix, a data step: set `disp_color` for the 8 WFI bands in the admin.
  - **Found, not fixed:** the flux plot draws each point's flux in its own units, so instruments with different zero points (31.4, 23.9, −6.1) share one axis meaninglessly.
- **2026-12-16 (part 2 build):**
  - **Model:** `CalculationRun(BaseModel)`, so `created_by` is the requester and no separate `requested_by` is needed. Two fields beyond the plan: `input_point_ids` (the viewer check reads the row, not the input file) and `lease_token` (a fresh UUID per claim, so a worker whose lease expired and was re-claimed can't post over the new holder). `version` is the worker's version dict as canonical JSON. Migration `0016_calculationrun` also creates `work_calculations` and "Calculation Workers".
  - **Reuse needs the same input:** `start` reuses an active run only if its fingerprint matches the requester's input, so a user who sees different data gets their own run.
  - **Inputs:** points with any data-quality flag (bad data, superseded re-posts) are left out. Magnitude-only points are listed in `dropped` ("magnitude only (no flux)"); converting them to fluxes can come later. The fingerprint covers the points only, not the redshift.
  - **Endpoints:** a browser session isn't accepted at `/worker/` at all (401), only a token; a token without the permission gets 403. Bad bodies get 400, an unknown run 404, a lost lease 409.
  - **Settings:** optional `[calculations]` section in `settings.ini`: `JOB_LOGS_DIR` (default `<app>/job_logs`, git-ignored), `LEASE_SECONDS` (600), `MAX_ATTEMPTS` (3).
  - **STZ code version in manifests:** `STZ_VERSION` from the environment, else the commit of the checkout's `.git`, else `unknown`.
  - **Tests:** `test_calculations.py` (26, including two real threads pressing "run" at once). Suite 206 tests OK, ruff OK, `makemigrations --check` clean.
- **2026-12-16 (part 3 build):**
  - **Image:** `inference/`, Python 3.12-slim, CPU PyTorch 2.7.1, SELDON `v1.3.0` from git, one weights config at a pinned Hugging Face revision (build arguments), 2.6 GB on arm64. `requirements.txt` pinned from `pip freeze` in the image.
  - **No filter mapping needed:** the model's own band list already has the 8 Roman WFI filters (`f062`…`f213`), plus LSST, DES, PS1 and ZTF. The plug-in looks bands up lower-cased; unknown bands are skipped and listed in the manifest.
  - **SELDON downloads its filter curves (sncosmo) on every load.** The Dockerfile loads the model once at build, so they're in the image: the tests pass with the network off.
  - **Same numbers as the notebook path:** AT2026amqu (86 points) gives SNIa 0.286, z 0.264, as in the exploration. About 0.2 s per light curve after a 5 s load; a result is about 23 KB of JSON. AT2026amqt (2 points) runs with the few-points warning.
  - **Forecast:** 100 points per observed band, from 10 days before the first point to 10 after the last, on SELDON's zero point 27.5 (the tab converts it back for display).
  - **Compose:** an `inference` service behind the `inference` profile, so nobody pulls the image until they turn it on. The token defaults to empty in compose (a hard `${VAR:?}` would break every compose command); the runner stops with a clear message instead. `docker-compose.dev.yml` looks stale (old names, MySQL 8.0.25), so it's left alone.
  - **Tests:** 8 in the image (`tests/test_runner.py` with a fake STZ; `tests/test_seldon.py` with the real model). Ruff OK.
- **2026-12-16 (Jack, via Dave):** the plug-in reproduces his classifications and redshifts exactly, so open question 1 is settled. Known model issues (AT2026amrc comes out "KN 0.999") are the model's, and new weights are a drop-in rebuild.
- **2026-12-16 (part 4 build):**
  - **Views:** `calculation_views.py`, three `login_required` views: `modeling_fragment/<id>/`, `modeling/<id>/<calculation>/start/` (POST) and `.../status/`. Unknown transient or calculation 404, GET on start 405, no usable photometry 400 with the reason. The tab shows one section per calculation in `DISPLAYS`, so the next calculation adds a display function.
  - **The tab loads when first opened,** not with the page, so the transient page gets no extra photometry query. While a run is active the page polls the status view every 3 s, then reloads the fragment.
  - **Plots with `bokeh.embed.components`,** not `file_html` as the old plots do: the page already has BokehJS 2.4.2, so the fragment carries a script and two divs, and the side panel is a Django template.
  - **Band colours:** the fallback list is now one constant, `view_utils.BAND_FALLBACK_COLORS`, with `band_colors()` for the tab; the three old plots use the constant. The tab colours the bands of its own points in band-id order, like the detail plot, so colours match unless the detail plot also has magnitude-only bands.
  - **Radar:** classes in alphabetical order, radius = probability on a fixed 0-1 scale with labelled rings. A flat distribution (few points) draws a small polygon; that's the honest picture.
  - **Checked on real data:** the fragment for AT2026amqu, amrc and amqt with real SELDON results, in a rolled-back transaction on `YSE_SELDON`, screenshotted with headless Chrome.
  - **Tests:** 8 in `ModelingViewTests`. Suite 214 OK, ruff OK.
- **2026-12-16 (part 5, local end to end on `YSE_SELDON`):**
  - Worker account created in the admin (Django 4.0's add-user form needs a password: a random one, thrown away; production uses `set_unusable_password` from the shell, see Deploy). Token added under Auth Token → Tokens.
  - Pressing **Run SELDON (beta)** on AT2026amqu: result in 6.3 s, mostly the worker's idle poll. Then runs queued as Dave on all 13 Roman transients: all `SUCCESSFUL`, 26 provenance files. One run was claimed by a fake worker that never posted, with its lease pushed into the past: the real worker re-claimed it and finished it on attempt 2.
  - Model output, for Jack: 7 of 13 come out KN, 4 of them at 0.94-1.0. A known model issue, not a framework one.
  - **Changing `docker/.env` recreates `web`,** since `web` reads it too. Noted in Deploy.
  - Docs: `docker/README.md` section 7 (the worker), the `.env` variables, and the test-database name pin for a schema other than `YSE`.
- **2026-12-16 (amendment: NIRCam bands, Jack's go-ahead):** Eos (260 JWST NIRCam points) failed with "No points in bands SELDON knows". SELDON describes a band by its filter curve sampled on a fixed grid (0.01-100 µm, 2048 log-spaced points), and its learned layers work from the curve, so a new band needs only its curve. The plug-in (`seldon-plugin 2`) now samples the sncosmo curves listed in `SELDON_EXTRA_BANDS` exactly as TAE does and appends them after the model's 28, which keep their indices. The image adds the 20 NIRCam wide and medium filters.
  - Roman results are identical with and without the extra bands (tested). A run using an added band gets the warning "Uses bands SELDON was not trained on (…): an experimental result" and lists them in `untrained_bands`. The extra-band list is part of the version, so earlier runs show "newer model available".
  - Eos now runs: SLSN 0.18, CART 0.15, SNIIn 0.14, z 0.23. A flat answer, as expected from extrapolation.
  - **Checked with Jack:** adding bands moves nothing. With and without the extras, every original name keeps its index, rows 0-27 are bit-identical, and so is the band embedding computed for each name (`lsstr` included). `model.band_embedding` and `model.embedder.band_embedding` are one module.
  - **For Jack, open:** the stored curves come from the checkpoint. 22 of 28 match sncosmo 2.13.3 to float precision (DES, Roman, PS1, ZTF). All 6 LSST rows differ (max 0.04-0.22) though each has its band's central wavelength (within 0.005 µm): a different version of the same throughputs, not a mix-up. sncosmo now serves "LSST baseline total throughputs, v1.9" (retrieved 31 Oct 2026). Which version was the model trained with? Runs use the checkpoint's curves, so results aren't affected. Jack: the curves were cached some time before 31 Oct 2026, the model is robust to small changes in transmission, and it doesn't matter for Roman/JWST now; at his request, filed as skai-institute/seldon#9.
