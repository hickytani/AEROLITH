"""Paired held-out JSON evaluation for an NF4 base and its saved LoRA adapter."""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path


def subset_exact(expected, actual) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and subset_exact(value, actual[key]) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) == len(actual) and all(subset_exact(a, b) for a, b in zip(expected, actual))
    return expected == actual


def parse_generated(text: str) -> dict | None:
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def prompt_for(row: dict) -> str:
    # This is the exact training serialization with the target field left open.
    prefix = {"task_category": row.get("task_category", "engineering"), "input": row.get("input"), "context": row.get("context", {})}
    return json.dumps(prefix, ensure_ascii=False)[:-1] + ', "expected": '


def evaluate_model(model, tokenizer, rows: list[dict], adapter: str | None, max_new_tokens: int) -> dict:
    if adapter:
        from peft import PeftModel
        model = PeftModel.from_pretrained(model, adapter, is_trainable=False)
    model.eval()
    valid = exact = 0
    elapsed = []
    failures = []
    for row in rows:
        prompt = prompt_for(row)
        batch = tokenizer(prompt, return_tensors="pt", truncation=False)
        device = next(model.parameters()).device
        batch = {key: value.to(device) for key, value in batch.items()}
        started = time.perf_counter()
        try:
            with __import__("torch").inference_mode():
                generated = model.generate(**batch, do_sample=False, max_new_tokens=max_new_tokens,
                    pad_token_id=tokenizer.eos_token_id, eos_token_id=tokenizer.eos_token_id)
            text = tokenizer.decode(generated[0, batch["input_ids"].shape[1]:], skip_special_tokens=True)
            actual_obj = parse_generated(prompt + text)
            actual = actual_obj.get("expected") if actual_obj else None
        except Exception as exc:
            actual, text = None, ""
            failures.append({"id": row["id"], "error": f"{type(exc).__name__}: {exc}"})
        elapsed.append(time.perf_counter() - started)
        valid += int(isinstance(actual, dict))
        matched = isinstance(actual, dict) and subset_exact(row["expected_output"], actual)
        exact += int(matched)
        if not matched:
            failures.append({"id": row["id"], "category": row.get("task_category"), "actual": actual,
                "expected": row["expected_output"], "completion": text[-1800:]})
    return {"json_valid_rate": valid / max(1, len(rows)), "exact_expected_subset_accuracy": exact / max(1, len(rows)),
        "valid": valid, "exact": exact, "count": len(rows), "mean_latency_seconds": sum(elapsed) / max(1, len(elapsed)),
        "failures": failures}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--max-new-tokens", type=int, default=512)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    config_path = Path(args.config).resolve()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    dataset = (config_path.parent / config["dataset_path"]).resolve()
    rows = [json.loads(line) for line in (dataset / "test.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    adapter = (config_path.parent / config["output_dir"]).resolve()
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    free = int(__import__("subprocess").check_output(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], text=True).splitlines()[0])
    budget = int(config["training"].get("max_gpu_memory_mib", 5100))
    if budget > free - 512:
        raise RuntimeError(f"Evaluation memory cap {budget} MiB exceeds live free VRAM minus 512 MiB reserve ({free} MiB).")
    total = int(torch.cuda.get_device_properties(0).total_memory / (1024**2))
    torch.cuda.set_per_process_memory_fraction(min(0.9, budget / total), 0)
    torch.cuda.reset_peak_memory_stats(0)
    model_name, revision = config["base_model"], config["base_revision"]
    tokenizer = AutoTokenizer.from_pretrained(model_name, revision=revision)
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16)
    model = AutoModelForCausalLM.from_pretrained(model_name, revision=revision, quantization_config=quant, device_map="auto")
    started = datetime.now(timezone.utc).isoformat()
    baseline = evaluate_model(model, tokenizer, rows, None, args.max_new_tokens)
    candidate = evaluate_model(model, tokenizer, rows, str(adapter), args.max_new_tokens)
    promote = candidate["exact_expected_subset_accuracy"] > baseline["exact_expected_subset_accuracy"] and candidate["exact"] > 0
    result = {"status": "PAIRED_HELD_OUT_EVALUATION", "dataset_version": config["dataset_version"], "split": "test",
        "count": len(rows), "base_model": model_name, "base_revision": revision, "adapter": str(adapter),
        "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(), "baseline": baseline,
        "candidate": candidate, "peak_gpu_allocated_mib": round(torch.cuda.max_memory_allocated(0) / 1048576, 1),
        "peak_gpu_reserved_mib": round(torch.cuda.max_memory_reserved(0) / 1048576, 1),
        # A tie at zero is not an improvement.  Promotion requires the adapter
        # to beat the base on the held-out exact-match metric and produce at
        # least one correct held-out item.
        "promote_candidate": promote,
        "promotion_decision": "PROMOTED" if promote else "REJECTED_NO_HELD_OUT_EXACT_MATCH_IMPROVEMENT",
        "scope_note": "This measures structured held-out field accuracy only; it is not a geometric CAD acceptance score."}
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key not in {"baseline", "candidate"}}, indent=2))
    print(json.dumps({"baseline": {key: value for key, value in baseline.items() if key != "failures"},
        "candidate": {key: value for key, value in candidate.items() if key != "failures"}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
