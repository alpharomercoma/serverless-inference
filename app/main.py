"""Minimal GPU inference server for a Nebius Serverless AI Endpoint.

Everything is configured via environment variables (see .env.sample):
  MODEL_ID                Hugging Face causal-LM to serve
  DEFAULT_MAX_NEW_TOKENS  generation cap when the request omits one
  MAX_INPUT_CHARS         request-size guard

Nebius terminates TLS and enforces the bearer token in front of this app,
so the app itself stays auth-free and boring.
"""

import logging
import os
import time
from contextlib import asynccontextmanager

import torch
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("inference")

MODEL_ID = os.environ.get("MODEL_ID", "Qwen/Qwen2.5-0.5B-Instruct")
DEFAULT_MAX_NEW_TOKENS = int(os.environ.get("DEFAULT_MAX_NEW_TOKENS", "256"))
MAX_INPUT_CHARS = int(os.environ.get("MAX_INPUT_CHARS", "8000"))

state: dict = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    from transformers import AutoModelForCausalLM, AutoTokenizer

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if device == "cuda" else torch.float32
    log.info("Loading %s on %s (%s)...", MODEL_ID, device, dtype)
    t0 = time.time()
    state["tokenizer"] = AutoTokenizer.from_pretrained(MODEL_ID)
    state["model"] = AutoModelForCausalLM.from_pretrained(
        MODEL_ID, torch_dtype=dtype, device_map=device
    )
    state["model"].eval()
    state["device"] = device
    log.info("Model ready in %.1fs", time.time() - t0)
    yield
    state.clear()


app = FastAPI(title="nebius-rtx6000-inference", lifespan=lifespan)


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)
    max_new_tokens: int = Field(default=DEFAULT_MAX_NEW_TOKENS, ge=1, le=4096)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)


class GenerateResponse(BaseModel):
    model: str
    completion: str
    input_tokens: int
    output_tokens: int
    latency_s: float


@app.get("/healthz")
def healthz():
    return {
        "status": "ok" if "model" in state else "loading",
        "model": MODEL_ID,
        "device": state.get("device", "unknown"),
        "cuda": torch.cuda.is_available(),
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
    }


# Sync endpoint on purpose: FastAPI runs it in a worker thread, keeping the
# event loop (and /healthz) responsive during long generations.
@app.post("/generate", response_model=GenerateResponse)
def generate(req: GenerateRequest):
    if "model" not in state:
        raise HTTPException(status_code=503, detail="Model is still loading")

    tokenizer, model = state["tokenizer"], state["model"]
    messages = [{"role": "user", "content": req.prompt}]
    inputs = tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, return_tensors="pt", return_dict=True
    ).to(model.device)
    prompt_len = inputs["input_ids"].shape[-1]

    t0 = time.time()
    with torch.inference_mode():
        output = model.generate(
            **inputs,
            max_new_tokens=req.max_new_tokens,
            do_sample=req.temperature > 0,
            temperature=req.temperature if req.temperature > 0 else None,
            pad_token_id=tokenizer.eos_token_id,
        )
    new_tokens = output[0][prompt_len:]
    completion = tokenizer.decode(new_tokens, skip_special_tokens=True)

    return GenerateResponse(
        model=MODEL_ID,
        completion=completion,
        input_tokens=int(prompt_len),
        output_tokens=int(new_tokens.shape[-1]),
        latency_s=round(time.time() - t0, 3),
    )
