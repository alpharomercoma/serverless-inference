# RTX PRO 6000 is Blackwell (sm_120): it needs CUDA >= 12.8 and torch >= 2.7.
# The *runtime* (not devel) base keeps the image as small as a CUDA torch
# image gets; requirements install with --no-cache-dir for the same reason.
ARG BASE_IMAGE=pytorch/pytorch:2.7.1-cuda12.8-cudnn9-runtime
FROM ${BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    HF_HOME=/data/hf-cache

WORKDIR /srv

COPY app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/

EXPOSE 8080
# PORT is overridable so CONTAINER_PORT in .env stays the single source of truth.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
