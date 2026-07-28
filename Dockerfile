# CUDA 12.8 + torch 2.7 covers every GPU this repo targets, from Ampere
# (RTX 3090, sm_86) up to Blackwell (RTX PRO 6000, sm_120 — which *requires*
# CUDA >= 12.8). The *runtime* (not devel) base keeps the image as small as a
# CUDA torch image gets; requirements install with --no-cache-dir likewise.
ARG BASE_IMAGE=pytorch/pytorch:2.7.1-cuda12.8-cudnn9-runtime
FROM ${BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    HF_HOME=/data/hf-cache

WORKDIR /srv

COPY app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Pre-bake the default model into the image so scale-from-zero cold starts
# skip the Hugging Face download entirely. Set to "" to opt out, or point
# MODEL_ID elsewhere at runtime (it downloads on first start instead).
ARG PREFETCH_MODEL=Qwen/Qwen2.5-0.5B-Instruct
RUN if [ -n "$PREFETCH_MODEL" ]; then \
      python -c "from huggingface_hub import snapshot_download; snapshot_download('$PREFETCH_MODEL')"; \
    fi

COPY app/ ./app/

CMD ["python", "-u", "app/handler.py"]
