"""QLoRA runner, intentionally gated by immutable model revision and preflight."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from preflight import check_hardware
from validate_dataset import validate


def run(config_path: Path) -> None:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not re.fullmatch(r"[0-9a-f]{40}", str(config.get("base_revision", ""))):
        raise ValueError("Pin a verified 40-character immutable Hugging Face commit SHA before training.")
    dataset = (config_path.parent / config["dataset_path"]).resolve()
    dataset_report = validate(dataset)
    if dataset_report["dataset_version"] != config["dataset_version"]:
        raise ValueError("Configured dataset version does not match its manifest.")
    is_small_model = any(token in config.get("base_model", "") for token in ("0.5B", "0.6B", "0.5b", "0.6b"))
    if is_small_model:
        hardware = check_hardware(min_vram_mib=4096, min_ram_gib=12, min_available_ram_gib=1.0)
    else:
        hardware = check_hardware()
    try:
        import torch
        from datasets import Dataset
        from peft import LoraConfig
        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, TrainingArguments
        from trl import SFTTrainer
    except ImportError as exc:
        raise RuntimeError("Isolated training dependencies are missing; install ml-training/ separately.") from exc
    runtime = {
        "torch_version": torch.__version__,
        "torch_cuda_available": torch.cuda.is_available(),
        "cuda_bf16_supported": bool(torch.cuda.is_bf16_supported()) if torch.cuda.is_available() else False,
        "platform": platform.platform(),
        "bitsandbytes_installed": importlib.util.find_spec("bitsandbytes") is not None,
    }
    hardware["training_runtime"] = runtime
    if not runtime["torch_cuda_available"]:
        hardware.setdefault("blockers", []).append("Installed PyTorch is CPU-only; CUDA QLoRA cannot run in this environment.")
    elif not runtime["cuda_bf16_supported"]:
        hardware.setdefault("blockers", []).append("Detected CUDA device does not support the configured BF16 QLoRA compute dtype.")
    if platform.system() == "Windows" and not runtime["bitsandbytes_installed"]:
        hardware.setdefault("blockers", []).append("The isolated Windows training environment has no bitsandbytes backend for 4-bit QLoRA.")
    hardware["ready"] = hardware.get("ready", False) and not hardware.get("blockers")
    print(json.dumps(hardware, indent=2))
    if not hardware["ready"]:
        raise RuntimeError("Backend-aware training preflight failed; no model was downloaded and no training was started.")
    training = config["training"]
    peak_budget_mib = int(training.get("max_gpu_memory_mib", 5200))
    total_vram_mib = int(hardware.get("gpu", {}).get("vram_mib", 0))
    free_vram_mib = int(hardware.get("gpu", {}).get("free_vram_mib_at_check", 0))
    if peak_budget_mib <= 0 or peak_budget_mib > free_vram_mib - 512:
        raise RuntimeError(f"Configured GPU memory cap {peak_budget_mib} MiB must fit below measured free VRAM {free_vram_mib} MiB with a 512 MiB safety reserve; no model was downloaded.")
    torch.cuda.set_per_process_memory_fraction(min(0.9, peak_budget_mib / total_vram_mib), device=0)
    torch.cuda.reset_peak_memory_stats(0)

    output_path = Path(config["output_dir"])
    def save_oom_report(stage: str, error: BaseException) -> dict:
        stats = {
            "stage": stage,
            "error": f"{type(error).__name__}: {error}",
            "peak_allocated_mib": round(torch.cuda.max_memory_allocated(0) / (1024**2), 1),
            "peak_reserved_mib": round(torch.cuda.max_memory_reserved(0) / (1024**2), 1),
            "configured_cap_mib": peak_budget_mib,
            "training_started": stage == "training",
            "model_promoted": False,
            "hardware": hardware,
        }
        output_path.mkdir(parents=True, exist_ok=True)
        (output_path / "out-of-memory-report.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
        return stats
    base = config["base_model"]
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16)
    try:
        model = AutoModelForCausalLM.from_pretrained(base, revision=config["base_revision"], quantization_config=quant, device_map="auto")
    except torch.cuda.OutOfMemoryError as exc:
        report = save_oom_report("model_load", exc)
        raise RuntimeError(f"CUDA memory cap stopped model loading safely; measured peak {report['peak_allocated_mib']} MiB (cap {peak_budget_mib} MiB).") from exc
    tokenizer = AutoTokenizer.from_pretrained(base, revision=config["base_revision"])
    data = []
    for line in (dataset / "train.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            data.append({"text": json.dumps({"input": item.get("input", item.get("text")), "expected": item.get("expected_output", item.get("expected"))}, ensure_ascii=False)})
    args = TrainingArguments(output_dir=config["output_dir"], max_steps=training["max_steps"], learning_rate=training["learning_rate"],
        per_device_train_batch_size=training["per_device_train_batch_size"], gradient_accumulation_steps=training["gradient_accumulation_steps"],
        logging_steps=training["logging_steps"], save_steps=training["save_steps"], seed=training["seed"], report_to=[],
        gradient_checkpointing=True, bf16=True, optim="paged_adamw_8bit")
    trainer = SFTTrainer(model=model, tokenizer=tokenizer, train_dataset=Dataset.from_list(data), peft_config=LoraConfig(
        r=config["lora"]["rank"], lora_alpha=config["lora"]["alpha"], lora_dropout=config["lora"]["dropout"],
        target_modules=config["lora"]["target_modules"], task_type="CAUSAL_LM"), args=args, max_seq_length=training["max_seq_length"])
    started = datetime.now(timezone.utc).isoformat()
    try:
        trainer.train(resume_from_checkpoint=True if output_path.exists() else None)
    except torch.cuda.OutOfMemoryError as exc:
        report = save_oom_report("training", exc)
        raise RuntimeError(f"CUDA memory cap stopped training safely; measured peak {report['peak_allocated_mib']} MiB (cap {peak_budget_mib} MiB).") from exc
    peak_memory = {"allocated_mib": round(torch.cuda.max_memory_allocated(0) / (1024**2), 1), "reserved_mib": round(torch.cuda.max_memory_reserved(0) / (1024**2), 1), "configured_cap_mib": peak_budget_mib}
    trainer.save_model(config["output_dir"])
    metadata = {"status": "TRAINING_COMPLETED_EVALUATION_REQUIRED", "base_model": base, "base_revision": config["base_revision"],
        "dataset": dataset_report, "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(), "started_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(), "seed": training["seed"], "metrics": trainer.state.log_history, "hardware": hardware, "peak_memory": peak_memory,
        "promotion": "NOT_PROMOTED"}
    Path(config["output_dir"], "run-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    try:
        run(Path(sys.argv[1]))
    except Exception as exc:
        print(json.dumps({"status": "FAILED_OR_NOT_STARTED", "error": str(exc), "model_promoted": False}, indent=2))
        raise SystemExit(2)
