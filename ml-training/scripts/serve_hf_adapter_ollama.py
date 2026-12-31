"""Small loopback Ollama-compatible bridge for testing an HF LoRA candidate."""
from __future__ import annotations

import argparse
import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--model-tag", default="qwen2.5-coder:3b")
    parser.add_argument("--adapter", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=11435)
    parser.add_argument("--max-new-tokens", type=int, default=1200)
    parser.add_argument("--max-input-tokens", type=int, default=3072)
    parser.add_argument("--memory-cap-mib", type=int, default=5100)
    args = parser.parse_args()

    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    free = int(__import__("subprocess").check_output(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], text=True).splitlines()[0])
    total = int(torch.cuda.get_device_properties(0).total_memory / (1024**2))
    if not torch.cuda.is_available() or args.memory_cap_mib > free - 512:
        raise SystemExit(f"CUDA unavailable or configured memory cap does not fit: free={free} MiB cap={args.memory_cap_mib} MiB")
    torch.cuda.set_per_process_memory_fraction(min(0.9, args.memory_cap_mib / total), 0)
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=dtype)
    tokenizer = AutoTokenizer.from_pretrained(args.model, revision=args.revision)
    model = AutoModelForCausalLM.from_pretrained(args.model, revision=args.revision,
        quantization_config=quant, device_map="auto")
    model = PeftModel.from_pretrained(model, args.adapter, is_trainable=False)
    model.eval()
    infer_lock = threading.Lock()
    tag = {"name": args.model_tag, "model": args.model_tag,
        "modified_at": datetime.now(timezone.utc).isoformat(), "size": 0, "details": {"family": "qwen2", "parameter_size": "3B", "quantization_level": "NF4 + LoRA"}}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *values):
            print("HTTP", self.address_string(), fmt % values, flush=True)

        def send_json(self, status: int, value: dict) -> None:
            raw = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/api/tags":
                return self.send_json(200, {"models": [tag]})
            return self.send_json(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/api/generate":
                return self.send_json(404, {"error": "not found"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > 64000:
                    return self.send_json(413, {"error": "request body too large"})
                request = json.loads(self.rfile.read(size))
                system = str(request.get("system", ""))
                prompt = str(request.get("prompt", ""))
                schema = request.get("format")
                if not prompt or len(prompt) > 12000 or len(system) > 3000:
                    return self.send_json(400, {"error": "prompt exceeds local inference limits"})
                if isinstance(schema, dict):
                    system += "\nReturn JSON satisfying this schema:\n" + json.dumps(schema, ensure_ascii=False)
                messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
                encoded = tokenizer.apply_chat_template(messages, add_generation_prompt=True, return_tensors="pt")
                if encoded.shape[-1] > args.max_input_tokens:
                    return self.send_json(400, {"error": f"prompt token limit exceeded ({encoded.shape[-1]} > {args.max_input_tokens})"})
                encoded = encoded.to(next(model.parameters()).device)
                options = request.get("options") or {}
                max_new = min(max(int(options.get("num_predict", 512)), 32), args.max_new_tokens)
                started = time.perf_counter()
                with infer_lock, torch.inference_mode():
                    output = model.generate(input_ids=encoded, do_sample=False, max_new_tokens=max_new,
                        repetition_penalty=float(options.get("repeat_penalty", 1.12)),
                        pad_token_id=tokenizer.eos_token_id, eos_token_id=tokenizer.eos_token_id)
                text = tokenizer.decode(output[0, encoded.shape[-1]:], skip_special_tokens=True)
                elapsed_ns = int((time.perf_counter() - started) * 1e9)
                return self.send_json(200, {"model": tag["name"], "created_at": datetime.now(timezone.utc).isoformat(),
                    "response": text, "done": True, "total_duration": elapsed_ns, "prompt_eval_count": int(encoded.shape[-1]),
                    "eval_count": int(output.shape[-1] - encoded.shape[-1])})
            except Exception as exc:
                return self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    print(json.dumps({"status": "ready", "host": args.host, "port": args.port,
        "model": tag["name"], "base_model": args.model, "adapter": args.adapter, "free_gpu_mib_at_start": free,
        "cap_mib": args.memory_cap_mib, "max_input_tokens": args.max_input_tokens}), flush=True)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
