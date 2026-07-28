"""RunPod Serverless worker for GPU inference.

The model loads once per worker cold start (module import); every job on a
warm worker hits a hot model. Configured via environment variables set on
the RunPod template (see .env.sample):
  MODEL_ID                Hugging Face model to serve (text or multimodal)
  DEFAULT_MAX_NEW_TOKENS  generation cap when the job omits one
  MAX_INPUT_CHARS         request-size guard

Job input shape:  {"input": {"prompt": "...", "max_new_tokens": 256, "temperature": 0.7}}
"""

import logging
import os
import time

import runpod
import torch

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("worker")

MODEL_ID = os.environ.get("MODEL_ID", "Qwen/Qwen3.5-0.8B")
DEFAULT_MAX_NEW_TOKENS = int(os.environ.get("DEFAULT_MAX_NEW_TOKENS", "256"))
MAX_INPUT_CHARS = int(os.environ.get("MAX_INPUT_CHARS", "8000"))

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
DTYPE = torch.bfloat16 if DEVICE == "cuda" else torch.float32


def load_model():
    """Multimodal architectures (e.g. qwen3_5) load via AutoModelForMultimodalLM;
    plain text LLMs fall back to AutoModelForCausalLM. This service is text-only,
    so the tokenizer covers chat templating in both cases and the image
    processor (which would need torchvision) is never loaded."""
    from transformers import AutoTokenizer
    try:
        from transformers import AutoModelForMultimodalLM
        mdl = AutoModelForMultimodalLM.from_pretrained(MODEL_ID, dtype=DTYPE, device_map=DEVICE)
    except (ImportError, ValueError, KeyError):
        from transformers import AutoModelForCausalLM
        mdl = AutoModelForCausalLM.from_pretrained(MODEL_ID, dtype=DTYPE, device_map=DEVICE)
    return AutoTokenizer.from_pretrained(MODEL_ID), mdl


log.info("Loading %s on %s (%s)...", MODEL_ID, DEVICE, DTYPE)
_t0 = time.time()
tokenizer, model = load_model()
model.eval()
log.info("Model ready in %.1fs", time.time() - _t0)


def handler(job):
    inp = job.get("input") or {}

    prompt = inp.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return {"error": "input.prompt (non-empty string) is required"}
    if len(prompt) > MAX_INPUT_CHARS:
        return {"error": f"input.prompt exceeds {MAX_INPUT_CHARS} characters"}

    try:
        max_new_tokens = min(max(int(inp.get("max_new_tokens", DEFAULT_MAX_NEW_TOKENS)), 1), 4096)
        temperature = min(max(float(inp.get("temperature", 0.7)), 0.0), 2.0)
    except (TypeError, ValueError):
        return {"error": "max_new_tokens must be an int and temperature a float"}

    messages = [{"role": "user", "content": prompt}]
    inputs = tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True,
        return_tensors="pt", return_dict=True,
    ).to(model.device)
    prompt_len = inputs["input_ids"].shape[-1]

    t0 = time.time()
    with torch.inference_mode():
        output = model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
            do_sample=temperature > 0,
            temperature=temperature if temperature > 0 else None,
            pad_token_id=tokenizer.eos_token_id,
        )
    new_tokens = output[0][prompt_len:]

    return {
        "model": MODEL_ID,
        "completion": tokenizer.decode(new_tokens, skip_special_tokens=True),
        "input_tokens": int(prompt_len),
        "output_tokens": int(new_tokens.shape[-1]),
        "latency_s": round(time.time() - t0, 3),
        "device": DEVICE,
        "gpu": torch.cuda.get_device_name(0) if DEVICE == "cuda" else None,
    }


runpod.serverless.start({"handler": handler})
