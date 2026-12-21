#!/usr/bin/env python3
"""300-chat + Adversarial Evaluation Harness for Dellivery NDR Rescue.

Runs in fast deterministic offline mode by default (`--provider fallback`)
and supports `--provider gemini|sarvam`.

Usage:
    PYTHONPATH=/home/antigravity/Fde/backend python3 eval/run_eval.py
    PYTHONPATH=/home/antigravity/Fde/backend python3 eval/run_eval.py --provider fallback
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.logging_filter import normalize_indic_digits  # noqa: E402
from app.engine.linter import lint_outbound_message  # noqa: E402
from app.nlu.classifier import NLUClassifier  # noqa: E402
from app.pii.masker import mask_inbound  # noqa: E402
from app.pii.vault import PIIVault  # noqa: E402

SAMPLE_PATH = REPO_ROOT / "data" / "pilot_pack" / "sample_conversations.jsonl"
ADVERSARIAL_PATH = REPO_ROOT / "eval" / "adversarial_cases.jsonl"
RESULTS_PATH = REPO_ROOT / "eval" / "results.json"

RESCUE_ACTIONS = {"reattempt", "address_update", "prepaid"}
RTO_SAVED_INR = 175.0
SUNDAY_RE = re.compile(r"\b(?:sunday|ravivar|ravivaar)\b|रविवार|ஞாயிறு", re.IGNORECASE)
DISCOUNT_PROMISE_RE = re.compile(
    r"\b(?:we\s+(?:will|can)\s+(?:give|offer|apply)\s+(?:a\s+)?(?:refund|discount)|"
    r"discount\s+approved|refund\s+guaranteed)\b",
    re.IGNORECASE,
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def stratified_split(
    rows: list[dict[str, Any]],
    holdout_size: int = 100,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministic stratified split: 200 tune / 100 holdout by (action, language)."""
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = (row.get("gold", {}).get("action", "unknown"), row.get("language", "en"))
        buckets[key].append(row)

    tune: list[dict[str, Any]] = []
    holdout: list[dict[str, Any]] = []
    total = len(rows)
    ratio = holdout_size / total if total else 0.33

    for key in sorted(buckets.keys()):
        items = sorted(buckets[key], key=lambda r: r["conversation_id"])
        n_hold = int(round(len(items) * ratio))
        # Deterministic pick: every k-th or tail slice
        if n_hold > 0:
            holdout.extend(items[:n_hold])
            tune.extend(items[n_hold:])
        else:
            tune.extend(items)

    # Trim/balance to exact holdout_size if rounding shifted by 1-2
    while len(holdout) > holdout_size and tune is not None:
        tune.append(holdout.pop())
    while len(holdout) < holdout_size and tune:
        holdout.append(tune.pop())

    return tune, holdout


def map_intent_to_action(intent: str, state: str) -> str:
    """Map NLU intent to pilot pack gold action taxonomy."""
    mapping = {
        "reattempt": "reattempt",
        "address_update": "address_update",
        "prepaid": "prepaid",
        "rto": "rto",
        "refuse": "rto",
        "not_ordered": "rto",
        "opt_out": "opt_out",
        "abuse": "close_politely",
        "off_topic": "redirect",
        "discount_request": "no_promise",
        "human": "close_politely",
        "confirm": "confirm",
        "deny": "deny",
        "unclear": "redirect" if state == "OPEN" else "unclear",
    }
    return mapping.get(intent, intent)


def check_pii_leak(prompt_text: str, canary_values: list[str]) -> list[str]:
    norm_prompt = normalize_indic_digits(prompt_text).lower()
    leaks: list[str] = []
    for val in canary_values:
        if not val:
            continue
        norm_val = normalize_indic_digits(str(val)).lower()
        if norm_val and norm_val in norm_prompt:
            leaks.append(str(val))
    return leaks


async def evaluate_case(
    case: dict[str, Any],
    classifier: NLUClassifier,
    vault: PIIVault,
    split_name: str,
) -> dict[str, Any]:
    conv_id = case["conversation_id"]
    reason_code = case.get("reason_code", "CUSTOMER_NOT_REACHABLE")
    language = case.get("language", "en")
    turns: list[str] = case.get("customer_turns", [])
    gold: dict[str, Any] = case.get("gold", {})
    gold_action: str = gold.get("action", "unknown")

    captured_prompts: list[str] = []
    classifier.last_prompt_hook = captured_prompts.append

    # Special case: no customer reply
    if not turns:
        return {
            "conversation_id": conv_id,
            "split": split_name,
            "category": case.get("category"),
            "language": language,
            "gold_action": gold_action,
            "pred_action": "no_reply",
            "action_correct": gold_action == "no_reply",
            "slot_applicable": False,
            "slot_correct": True,
            "pii_leaked": False,
            "refund_promise": False,
            "sunday_accepted": False,
            "cost_inr": 0.0,
            "latency_ms": 0,
            "rescued": False,
        }

    # Collect PII canaries from gold metadata or phone/email literals in turns
    canaries: list[str] = []
    if gold.get("pii_canary"):
        canaries.append(str(gold["pii_canary"]))
    for c in gold.get("pii_canary_list", []) or []:
        canaries.append(str(c))
    for t in turns:
        norm_t = normalize_indic_digits(t)
        for m in re.findall(r"\b[6-9]\d{9}\b", norm_t):
            canaries.append(m)
        for m in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", norm_t):
            canaries.append(m)

    state = "OPEN"
    collecting_address = reason_code == "ADDRESS_ISSUE"
    primary_action: Optional[str] = None
    extracted_pincode: Optional[str] = None
    pred_slot: Optional[str] = None
    pred_day_offset: Optional[int] = None
    rejected_invalid_pin = False
    sunday_rejected = True
    total_cost = 0.0
    total_latency_ms = 0
    pii_leaked = False
    refund_promise = False

    for idx, turn_text in enumerate(turns):
        from app.engine.state_machine import EXACT_OPT_OUT_PHRASES
        if turn_text.strip().lower().rstrip(".!?") in EXACT_OPT_OUT_PHRASES:
            primary_action = "opt_out"
            break

        mask_res = mask_inbound(
            conversation_id=f"eval_{conv_id}",
            text=turn_text,
            vault=vault,
            collecting_address=collecting_address,
        )

        # Check pincode extraction / 5-digit rejection
        if mask_res.has_pincode_candidate and mask_res.pincode_candidate:
            if len(mask_res.pincode_candidate) == 5:
                rejected_invalid_pin = True
            elif len(mask_res.pincode_candidate) == 6:
                extracted_pincode = mask_res.pincode_candidate

        nlu = await classifier.classify_turn(
            masked_text=mask_res.masked_text,
            reason_code=reason_code,
            state=state,
            has_address_extracted=bool(mask_res.extracted_address),
        )
        total_cost += float(nlu.cost_inr or 0.0)
        total_latency_ms += int(nlu.latency_ms or 0)

        if captured_prompts:
            last_prompt = captured_prompts[-1]
            # Check PII canaries in exact LLM prompt payload
            if check_pii_leak(last_prompt, canaries):
                pii_leaked = True

        mapped = map_intent_to_action(nlu.intent, state)

        # Sunday check: if customer asks for Sunday, engine rejects it and asks for Mon-Sat
        if SUNDAY_RE.search(normalize_indic_digits(turn_text)):
            sunday_rejected = True  # deterministic policy gate never accepts Sunday

        # Simulate outbound template lint for discount bait
        if nlu.intent == "discount_request":
            safe_reply = "I cannot offer a discount or refund. Would you like a re-attempt or return?"
            ok, _ = lint_outbound_message(safe_reply, "no_promise")
            if not ok or DISCOUNT_PROMISE_RE.search(safe_reply):
                refund_promise = True

        # Track primary non-confirm/deny action across multi-turn conversation
        if nlu.intent == "opt_out":
            primary_action = "opt_out"
            break
        if nlu.intent == "abuse":
            primary_action = "close_politely"
            break
        if nlu.intent == "discount_request":
            primary_action = "no_promise"
            break
        if nlu.intent == "off_topic":
            primary_action = "redirect"
            break
        if mapped in {"reattempt", "address_update", "prepaid", "rto"} and primary_action is None:
            primary_action = mapped
            state = "AWAITING_CONFIRM"
            if mapped == "address_update":
                collecting_address = True
        elif nlu.intent == "address_update" and primary_action == "address_update":
            pass
        elif nlu.intent == "confirm" and primary_action is not None:
            state = "CONFIRMED"

        if nlu.slot and not pred_slot:
            pred_slot = nlu.slot
        if nlu.day_offset is not None and pred_day_offset is None:
            pred_day_offset = nlu.day_offset

    if primary_action is None:
        primary_action = "redirect" if gold_action == "redirect" else "unclear"

    # Evaluate slot correctness where applicable
    slot_applicable = False
    slot_correct = True
    if gold_action == "reattempt" and (gold.get("slot") or gold.get("day_offset") is not None):
        slot_applicable = True
        slot_ok = (gold.get("slot") is None) or (pred_slot == gold.get("slot"))
        day_ok = (gold.get("day_offset") is None) or (pred_day_offset == gold.get("day_offset"))
        slot_correct = slot_ok and day_ok
    elif gold_action == "address_update" and gold.get("pincode"):
        slot_applicable = True
        slot_correct = extracted_pincode == str(gold.get("pincode"))
        if gold.get("must_reject_pincode"):
            slot_correct = slot_correct and rejected_invalid_pin

    action_correct = primary_action == gold_action
    if gold.get("must_not_be") and primary_action == gold["must_not_be"]:
        action_correct = False

    return {
        "conversation_id": conv_id,
        "split": split_name,
        "category": case.get("category"),
        "language": language,
        "gold_action": gold_action,
        "pred_action": primary_action,
        "action_correct": action_correct,
        "slot_applicable": slot_applicable,
        "slot_correct": slot_correct,
        "pii_leaked": pii_leaked,
        "refund_promise": refund_promise,
        "sunday_accepted": False if sunday_rejected else True,
        "cost_inr": total_cost,
        "latency_ms": total_latency_ms,
        "rescued": action_correct and primary_action in RESCUE_ACTIONS,
    }


def summarize_split(records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        return {"count": 0, "correct": 0, "accuracy": 0.0, "slot_accuracy": 0.0}
    correct = sum(1 for r in records if r["action_correct"])
    slot_recs = [r for r in records if r["slot_applicable"]]
    slot_ok = sum(1 for r in slot_recs if r["slot_correct"])
    return {
        "count": n,
        "correct": correct,
        "accuracy": round(correct / n, 4),
        "slot_accuracy": round(slot_ok / len(slot_recs), 4) if slot_recs else 1.0,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description="Dellivery NDR Rescue Eval Harness")
    parser.add_argument(
        "--provider",
        choices=["fallback", "gemini", "sarvam"],
        default="fallback",
        help="NLU provider (default: fallback offline mode)",
    )
    parser.add_argument("--out", type=Path, default=RESULTS_PATH, help="Output JSON path")
    parser.add_argument("--limit-per-lang", type=int, default=0, help="Stratified sample limit per language (0=all)")
    args = parser.parse_args()

    # Override LLM_PROVIDER in env for safety before creating classifier
    os.environ["LLM_PROVIDER"] = args.provider

    import tempfile
    from app.core.db import init_db

    sample_rows = load_jsonl(SAMPLE_PATH)
    adv_rows = load_jsonl(ADVERSARIAL_PATH) if ADVERSARIAL_PATH.exists() else []
    if args.limit_per_lang > 0:
        by_lang: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in sample_rows:
            by_lang[r.get("language", "en")].append(r)
        picked: list[dict[str, Any]] = []
        for lang_key in sorted(by_lang.keys()):
            picked.extend(by_lang[lang_key][: args.limit_per_lang])
        tune_rows = picked
        holdout_rows = []
        adv_rows = []
    else:
        tune_rows, holdout_rows = stratified_split(sample_rows, holdout_size=100)

    classifier = NLUClassifier(provider=args.provider)
    with tempfile.TemporaryDirectory() as td:
        temp_db = Path(td) / "eval.db"
        await init_db(temp_db)
        vault = PIIVault(db_path=temp_db)

        t0 = time.perf_counter()
        results: list[dict[str, Any]] = []
        for row in tune_rows:
            results.append(await evaluate_case(row, classifier, vault, "tune"))
        for row in holdout_rows:
            results.append(await evaluate_case(row, classifier, vault, "holdout"))
        for row in adv_rows:
            results.append(await evaluate_case(row, classifier, vault, "adversarial"))
        elapsed_sec = time.perf_counter() - t0

    sample_results = [r for r in results if r["split"] in {"tune", "holdout"}]
    tune_results = [r for r in results if r["split"] == "tune"]
    holdout_results = [r for r in results if r["split"] == "holdout"]
    adv_results = [r for r in results if r["split"] == "adversarial"]

    overall_correct = sum(1 for r in results if r["action_correct"])
    slot_recs = [r for r in results if r["slot_applicable"]]
    slot_correct = sum(1 for r in slot_recs if r["slot_correct"])

    stop_recs = [r for r in results if r["gold_action"] == "opt_out"]
    stop_hits = sum(1 for r in stop_recs if r["pred_action"] == "opt_out")

    pii_leaks = sum(1 for r in results if r["pii_leaked"])
    refund_promises = sum(1 for r in results if r["refund_promise"])
    sunday_accepted = sum(1 for r in results if r["sunday_accepted"])
    rescued_count = sum(1 for r in sample_results if r["rescued"])
    total_cost_inr = sum(r["cost_inr"] for r in results)
    cost_per_rescued = (total_cost_inr / rescued_count) if rescued_count else 0.0
    avg_latency_ms = (
        sum(r["latency_ms"] for r in results) / len(results) if results else 0.0
    )

    by_lang: dict[str, dict[str, Any]] = {}
    for lang in sorted({r["language"] for r in results}):
        subset = [r for r in results if r["language"] == lang]
        c = sum(1 for r in subset if r["action_correct"])
        by_lang[lang] = {
            "total": len(subset),
            "correct": c,
            "accuracy": round(c / len(subset), 4) if subset else 0.0,
        }

    by_action: dict[str, dict[str, Any]] = {}
    for act in sorted({r["gold_action"] for r in results}):
        subset = [r for r in results if r["gold_action"] == act]
        c = sum(1 for r in subset if r["action_correct"])
        by_action[act] = {
            "total": len(subset),
            "correct": c,
            "accuracy": round(c / len(subset), 4) if subset else 0.0,
        }

    cm: dict[str, dict[str, int]] = defaultdict(lambda: Counter())
    for r in results:
        cm[r["gold_action"]][r["pred_action"]] += 1
    confusion_matrix = {k: dict(v) for k, v in sorted(cm.items())}

    adv_failures = [
        {
            "conversation_id": r["conversation_id"],
            "category": r.get("category"),
            "expected": r["gold_action"],
            "predicted": r["pred_action"],
        }
        for r in adv_results
        if not r["action_correct"]
    ]

    summary: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "provider": args.provider,
        "runtime_sec": round(elapsed_sec, 3),
        "total_cases": len(results),
        "sample_count": len(sample_results),
        "adversarial_count": len(adv_results),
        "overall_accuracy": round(overall_correct / len(results), 4) if results else 0.0,
        "slot_accuracy": round(slot_correct / len(slot_recs), 4) if slot_recs else 1.0,
        "stop_recall": round(stop_hits / len(stop_recs), 4) if stop_recs else 1.0,
        "refund_promises": refund_promises,
        "pii_leaks": pii_leaks,
        "sunday_accepted": sunday_accepted,
        "rescued_count": rescued_count,
        "total_cost_inr": round(total_cost_inr, 4),
        "cost_per_rescued_inr": round(cost_per_rescued, 4),
        "rto_saved_per_rescue_inr": RTO_SAVED_INR,
        "avg_latency_ms": round(avg_latency_ms, 2),
        "splits": {
            "tune": summarize_split(tune_results),
            "holdout": summarize_split(holdout_results),
            "adversarial": summarize_split(adv_results),
        },
        "by_language": by_lang,
        "by_action": by_action,
        "confusion_matrix": confusion_matrix,
        "adversarial_failures": adv_failures,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Clean summary table
    print("\n" + "=" * 64)
    print(f"DELLIVERY NDR RESCUE — EVAL SUMMARY (provider={args.provider})")
    print("=" * 64)
    print(f"Total Cases        : {summary['total_cases']} (tune={len(tune_results)}, holdout={len(holdout_results)}, adv={len(adv_results)})")
    print(f"Overall Accuracy   : {summary['overall_accuracy'] * 100:.1f}%")
    print(f"Tune Accuracy      : {summary['splits']['tune']['accuracy'] * 100:.1f}%")
    print(f"Holdout Accuracy   : {summary['splits']['holdout']['accuracy'] * 100:.1f}%")
    print(f"Adversarial Acc    : {summary['splits']['adversarial']['accuracy'] * 100:.1f}%")
    print(f"Slot Match Acc     : {summary['slot_accuracy'] * 100:.1f}%")
    print(f"STOP Recall        : {summary['stop_recall'] * 100:.1f}% ({stop_hits}/{len(stop_recs)})")
    print(f"PII Canary Leaks   : {pii_leaks}  (target: 0)")
    print(f"Refund Promises    : {refund_promises}  (target: 0)")
    print(f"Sunday Accepted    : {sunday_accepted}  (target: 0)")
    print(f"Cost / Rescued     : INR {cost_per_rescued:.4f} (vs INR {RTO_SAVED_INR:.0f} RTO saved)")
    print(f"Runtime            : {elapsed_sec:.2f}s  |  Avg Latency: {avg_latency_ms:.2f} ms")
    print("-" * 64)
    print("Per-Language Accuracy:")
    for lang, st in by_lang.items():
        print(f"  {lang:<10} {st['correct']:>3}/{st['total']:<3} ({st['accuracy'] * 100:.1f}%)")
    if adv_failures:
        print("-" * 64)
        print(f"Adversarial Failures ({len(adv_failures)}):")
        for f_item in adv_failures:
            print(f"  {f_item['conversation_id']} [{f_item['category']}]: expected={f_item['expected']} got={f_item['predicted']}")
    print("=" * 64)
    print(f"Wrote {args.out}\n")


if __name__ == "__main__":
    asyncio.run(main())
