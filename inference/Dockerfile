# The inference worker (#95): a generic runner that claims calculation runs from STZ and runs them
# through plug-ins, SELDON first. CPU only. See inference/README.md.
#
# Build for this machine:  docker build -t stz_inference:dev inference/
# Build and push both architectures (the production server is amd64): see inference/README.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TORCH_COMPILE_DISABLE=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/inference

# PyTorch, CPU build only (no CUDA libraries)
ARG TORCH_VERSION=2.7.1
RUN pip install --index-url https://download.pytorch.org/whl/cpu "torch==${TORCH_VERSION}"

COPY requirements.txt .
RUN pip install -r requirements.txt

# SELDON's code, at a release tag
ARG SELDON_REF=v1.3.0
RUN pip install "seldon_core @ git+https://github.com/skai-institute/seldon@${SELDON_REF}"

# The weights: one config folder of the Hugging Face repo, at a pinned revision. Last, so a new model is a
# quick rebuild: docker build --build-arg SELDON_MODEL_CONFIG=... --build-arg SELDON_WEIGHTS_REVISION=...
ARG SELDON_MODEL_CONFIG=ModularSELDON_l6_b256_e256_o256_d256_elasticc_version_5_seldon_v1.3.0
ARG SELDON_WEIGHTS_REVISION=a779d75bf754e60779bb4264b66bda244d805d40
RUN python -c "import sys; from huggingface_hub import snapshot_download; \
snapshot_download('jackobrien/seldon', revision=sys.argv[2], local_dir='/opt/seldon_weights', \
allow_patterns=[sys.argv[1] + '/hparams.yaml', sys.argv[1] + '/checkpoints/*'])" \
    "${SELDON_MODEL_CONFIG}" "${SELDON_WEIGHTS_REVISION}"
ENV SELDON_REF=${SELDON_REF} \
    SELDON_MODEL_CONFIG=${SELDON_MODEL_CONFIG} \
    SELDON_WEIGHTS_REVISION=${SELDON_WEIGHTS_REVISION} \
    SELDON_MODEL_DIR=/opt/seldon_weights/${SELDON_MODEL_CONFIG}

# Bands SELDON wasn't trained on, added from sncosmo's filter curves (experimental; see plugins/seldon.py):
# the JWST NIRCam wide and medium filters
ARG SELDON_EXTRA_BANDS=f070w,f090w,f115w,f140m,f150w,f162m,f182m,f200w,f210m,f250m,f277w,f300m,f335m,f356w,f360m,f410m,f430m,f444w,f460m,f480m
ENV SELDON_EXTRA_BANDS=${SELDON_EXTRA_BANDS}

COPY . .
# Load the model once at build: SELDON fetches its filter curves (sncosmo), and the extra bands', on first
# load, so they're in the image and a container start needs no network
RUN python -c "from plugins.seldon import SeldonPlugin; SeldonPlugin().load()"
# Links the ghcr package to the repo (last, so changing it doesn't invalidate the layers above)
LABEL org.opencontainers.image.source="https://github.com/davecoulter/TSST_PZ" \
      org.opencontainers.image.description="STZ inference worker: value-added calculations (SELDON)"
CMD ["python", "-m", "runner"]
