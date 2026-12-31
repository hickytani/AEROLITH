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
    limits = config.get("hardware", {})
    hardware = check_hardware(
        min_vram_mib=int(limits.get("min_vram_mib", 4096)),
        min_ram_gib=float(limits.get("min_ram_gib", 7.0)),
        min_available_ram_gib=float(limits.get("min_available_ram_gib", 3.0)),
        min_free_disk_gib=float(limits.get("min_free_disk_gib", 20.0)),
    )
    try:
        import torch
        from datasets import Dataset
        from peft import LoraConfig
        from transformers.trainer_utils import get_last_checkpoint
        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
        from trl import SFTConfig, SFTTrainer
    except ImportError as exc:
        raise RuntimeError("Isolated training dependencies are missing; install ml-training/ separately.") from exc
    runtime = {
        "torch_version": torch.__version__,
        "torch_cuda_available": torch.cuda.is_available(),
        "cuda_bf16_supported": bool(torch.cuda.is_bf16_supported()) if torch.cuda.is_available() else False,
        "platform": platform.platform(),
        "python": sys.version,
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

    output_path = (config_path.resolve().parent / config["output_dir"]).resolve()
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
    compute_dtype = torch.bfloat16 if runtime["cuda_bf16_supported"] else torch.float16
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=compute_dtype)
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
            data.append({"text": json.dumps({"task_category": item.get("task_category", "engineering"), "input": item.get("input", item.get("text")),
                "context": item.get("context", {}), "expected": item.get("expected_output", item.get("expected"))}, ensure_ascii=False)})
    max_seq_length = int(training["max_seq_length"])
    token_lengths = [len(tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"]) for text in (row["text"] for row in data)]
    truncation = {"records": len(token_lengths), "max_seq_length": max_seq_length,
        "longest_untruncated_tokens": max(token_lengths, default=0), "records_truncated": sum(n > max_seq_length for n in token_lengths),
        "max_tokens_removed": max((n - max_seq_length for n in token_lengths if n > max_seq_length), default=0)}
    if truncation["records_truncated"] / max(1, truncation["records"]) > float(training.get("max_truncated_fraction", 0.05)):
        raise RuntimeError(f"Configured sequence length would truncate {truncation['records_truncated']}/{truncation['records']} records: {truncation}")
    args = SFTConfig(output_dir=str(output_path), max_steps=training["max_steps"], learning_rate=training["learning_rate"],
        per_device_train_batch_size=training["per_device_train_batch_size"], gradient_accumulation_steps=training["gradient_accumulation_steps"],
        logging_steps=training["logging_steps"], save_steps=training["save_steps"], seed=training["seed"], report_to=[],
        gradient_checkpointing=True, gradient_checkpointing_kwargs={"use_reentrant": False}, bf16=compute_dtype == torch.bfloat16,
        fp16=compute_dtype == torch.float16, optim="paged_adamw_8bit", max_seq_length=max_seq_length,
        dataset_text_field="text", packing=False)
    trainer = SFTTrainer(model=model, processing_class=tokenizer, train_dataset=Dataset.from_list(data), peft_config=LoraConfig(
        r=config["lora"]["rank"], lora_alpha=config["lora"]["alpha"], lora_dropout=config["lora"]["dropout"],
        target_modules=config["lora"]["target_modules"], task_type="CAUSAL_LM"), args=args)
    started = datetime.now(timezone.utc).isoformat()
    checkpoint = get_last_checkpoint(str(output_path)) if output_path.exists() else None
    hardware["training_started"] = True
    try:
        trainer.train(resume_from_checkpoint=checkpoint)
    except torch.cuda.OutOfMemoryError as exc:
        report = save_oom_report("training", exc)
        raise RuntimeError(f"CUDA memory cap stopped training safely; measured peak {report['peak_allocated_mib']} MiB (cap {peak_budget_mib} MiB).") from exc
    peak_memory = {"allocated_mib": round(torch.cuda.max_memory_allocated(0) / (1024**2), 1), "reserved_mib": round(torch.cuda.max_memory_reserved(0) / (1024**2), 1), "configured_cap_mib": peak_budget_mib}
    trainer.save_model(str(output_path))
    metadata = {"status": "TRAINING_COMPLETED_EVALUATION_REQUIRED", "base_model": base, "base_revision": config["base_revision"],
        "dataset": dataset_report, "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(), "started_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(), "seed": training["seed"], "metrics": trainer.state.log_history, "hardware": hardware,
        "sequence_audit": truncation, "compute_dtype": str(compute_dtype), "peak_memory": peak_memory,
        "promotion": "NOT_PROMOTED"}
    (output_path / "run-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    try:
        run(Path(sys.argv[1]))
    except Exception as exc:
        print(json.dumps({"status": "FAILED_OR_NOT_STARTED", "error": str(exc), "model_promoted": False}, indent=2))
        raise SystemExit(2)
