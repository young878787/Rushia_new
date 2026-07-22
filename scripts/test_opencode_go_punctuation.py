#!/usr/bin/env python3
"""
Small OpenCode Go punctuation probe.

This script intentionally does not import transcribe_pipeline.py, so testing the
OpenCode API does not require torch/VAD/audio dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv


DEFAULT_MODEL = "deepseek-v4-flash"
DEFAULT_URL = "https://opencode.ai/zen/go/v1/chat/completions"
DEFAULT_TEXT = (
    "あとありがとうつぼめちゃんちょっと待ってねよしアクトちゃんありがとう"
    "エンキちゃんありがとうダートちゃんありがとうインビジちゃんありがとう"
)


SYSTEM_PROMPT = (
    "あなたは日本語ASRテキスト専用の句読点復元エンジンです。\n"
    "入力はVTuber配信・歌枠・雑談の音声書き起こしです。"
    "聞こえた語句を保ったまま、読みやすくなる最小限の句読点だけを挿入してください。\n\n"
    "【厳守するルール】\n"
    "・入力の文字、語順、表記、言い淀み、名前、固有名詞を変更しない\n"
    "・語句の追加、削除、置換、誤字修正、漢字変換、かな変換をしない\n"
    "・翻訳、要約、説明、注釈、前置き、見出し、タグ、ラベルを出力しない\n"
    "・改行を追加しない。1行のテキストとして返す\n"
    "・出力は句読点を付けた本文のみ\n\n"
    "【追加してよい文字】\n"
    "・句点: 。\n"
    "・読点: 、\n"
    "・疑問符: ？\n"
    "・感嘆符: ！\n"
    "・省略記号: …\n\n"
    "【句読点の付け方】\n"
    "・文末、強い感情、疑問、呼びかけ、話題転換に自然な句読点を入れる\n"
    "・読点（、）は息継ぎ、並列、呼びかけ、長い修飾の切れ目にだけ入れる\n"
    "・短い文節ごとに読点を機械的に入れすぎない\n"
    "・名前や『ありがとう』が連続する箇所は、列挙として自然に区切る"
)


def env_value(name: str, fallback_name: str | None, default: str) -> str:
    value = os.getenv(name)
    if value:
        return value
    if fallback_name:
        fallback_value = os.getenv(fallback_name)
        if fallback_value:
            return fallback_value
    return default


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Probe OpenCode Go chat/completions for Japanese punctuation output.",
    )
    parser.add_argument(
        "--text",
        default=None,
        help="Text to punctuate. If omitted, uses --chunk-results-jsonl or a short built-in sample.",
    )
    parser.add_argument(
        "--chunk-results-jsonl",
        "--partial-jsonl",
        dest="chunk_results_jsonl",
        type=Path,
        default=None,
        help="Read one text field from a chunk_results.jsonl file.",
    )
    parser.add_argument(
        "--chunk-index",
        type=int,
        default=None,
        help="When using --chunk-results-jsonl, select this chunk_index. Defaults to first line.",
    )
    parser.add_argument(
        "--model",
        default=env_value("PUNCTUATION_MODEL", "OPENCODE_GO_PUNCTUATION_MODEL", DEFAULT_MODEL),
        help=f"Model id. Default: env PUNCTUATION_MODEL or {DEFAULT_MODEL}.",
    )
    parser.add_argument(
        "--url",
        default=os.getenv("OPENCODE_GO_CHAT_COMPLETIONS_URL", DEFAULT_URL),
        help="OpenCode Go chat/completions endpoint.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(env_value("PUNCTUATION_TIMEOUT", "OPENCODE_GO_TIMEOUT", "180")),
        help="HTTP request timeout seconds. Default: env PUNCTUATION_TIMEOUT or 180.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=int(env_value("PUNCTUATION_MAX_TOKENS", "OPENCODE_GO_MAX_TOKENS", "1200")),
        help="Maximum output tokens. Use this to catch prompt drift. Default: env PUNCTUATION_MAX_TOKENS or 1200.",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Sampling temperature. Default: 0.",
    )
    parser.add_argument(
        "--thinking",
        choices=["disabled", "enabled", "omit"],
        default=env_value("PUNCTUATION_THINKING", "OPENCODE_GO_THINKING", "disabled"),
        help="DeepSeek thinking mode control. Default: env PUNCTUATION_THINKING or disabled.",
    )
    parser.add_argument(
        "--reasoning-effort",
        choices=["high", "max"],
        default=None,
        help="Optional DeepSeek reasoning effort when thinking is enabled.",
    )
    parser.add_argument(
        "--raw-out",
        type=Path,
        default=None,
        help="Optional path to write raw JSON response.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print payload summary without calling the API.",
    )
    return parser.parse_args()


def load_text(args: argparse.Namespace) -> str:
    if args.text:
        return args.text.strip()

    if args.chunk_results_jsonl:
        with args.chunk_results_jsonl.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                item = json.loads(line)
                if args.chunk_index is not None and item.get("chunk_index") != args.chunk_index:
                    continue
                text = str(item.get("text", "")).strip()
                if text:
                    return text
        raise ValueError("No matching text found in chunk results JSONL")

    return DEFAULT_TEXT


def build_payload(text: str, args: argparse.Namespace) -> dict[str, Any]:
    user_prompt = (
        "以下のASRテキストに日本語の句読点（。、！？…）だけを必要最小限で追加してください。\n"
        "文字・語順・表記は変更せず、改行・説明・ラベルは出力しないでください。\n"
        "句読点を付けた本文のみを返してください。\n\n"
        "<input>\n"
        f"{text}\n"
        "</input>"
    )
    payload: dict[str, Any] = {
        "model": args.model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
    }
    if args.thinking != "omit":
        payload["thinking"] = {"type": args.thinking}
    if args.reasoning_effort:
        payload["reasoning_effort"] = args.reasoning_effort
    return payload


def extract_content(data: dict[str, Any]) -> str:
    try:
        return str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"Unexpected OpenCode response shape: {json.dumps(data, ensure_ascii=False)[:1000]}") from exc


def print_result(text: str, output: str, elapsed: float, data: dict[str, Any]) -> None:
    input_len = len(text)
    output_len = len(output)
    ratio = output_len / max(input_len, 1)
    usage = data.get("usage")
    message = data.get("choices", [{}])[0].get("message", {})
    reasoning = str(message.get("reasoning_content", "") or "")
    finish_reason = data.get("choices", [{}])[0].get("finish_reason")

    print("=== OpenCode Go punctuation probe ===")
    print(f"elapsed_seconds={elapsed:.2f}")
    print(f"input_chars={input_len}")
    print(f"output_chars={output_len}")
    print(f"output/input_ratio={ratio:.2f}")
    print(f"finish_reason={finish_reason}")
    print(f"reasoning_chars={len(reasoning)}")
    if usage is not None:
        print(f"usage={json.dumps(usage, ensure_ascii=False)}")
    print()
    print("=== input ===")
    print(text)
    print()
    print("=== output ===")
    print(output)
    print()

    if ratio > 1.35:
        print("WARNING: output is much longer than input; prompt or max_tokens likely needs tightening.")
    elif ratio < 0.65:
        print("WARNING: output is much shorter than input; model may have summarized or truncated.")
    else:
        print("OK: output length is close to input length.")


def main() -> int:
    load_dotenv()
    args = parse_args()

    api_key = os.getenv("OPENCODE_GO_API_KEY", "").strip()
    if not api_key and not args.dry_run:
        print("ERROR: OPENCODE_GO_API_KEY is empty. Fill .env or set the env var.", file=sys.stderr)
        return 2

    text = load_text(args)
    payload = build_payload(text, args)

    print(f"model={args.model}")
    print(f"url={args.url}")
    print(f"timeout={args.timeout}")
    print(f"max_tokens={args.max_tokens}")
    print(f"thinking={args.thinking}")
    print(f"input_chars={len(text)}")

    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    started = time.monotonic()
    response = requests.post(
        args.url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=args.timeout,
    )
    elapsed = time.monotonic() - started

    try:
        data = response.json()
    except json.JSONDecodeError:
        data = {"raw_text": response.text}

    if args.raw_out:
        args.raw_out.parent.mkdir(parents=True, exist_ok=True)
        args.raw_out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"raw_response_written={args.raw_out}")

    if response.status_code >= 400:
        print(f"ERROR: HTTP {response.status_code}", file=sys.stderr)
        print(json.dumps(data, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    output = extract_content(data)
    print_result(text, output, elapsed, data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
