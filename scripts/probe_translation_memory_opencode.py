from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rushia_memory.translation import create_client_from_env, translate_segment


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Probe OpenCode translation-memory API without printing secrets.")
    parser.add_argument(
        "--text",
        default="るしあはネクロマンサーです。",
        help="Short Japanese text to translate for the probe.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        client = create_client_from_env()
    except Exception as exc:  # noqa: BLE001 - command reports env/config status.
        print(
            json.dumps(
                {
                    "ok": False,
                    "stage": "create_client",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
                ensure_ascii=False,
            )
        )
        return 1

    try:
        result = translate_segment(
            client,
            {"text": args.text, "raw_text": args.text},
            glossary_hits=[{"ja": "ネクロマンサー", "zh": "死靈法師"}],
        )
    except requests.exceptions.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        print(
            json.dumps(
                {
                    "ok": False,
                    "stage": "translate_segment",
                    "error_type": type(exc).__name__,
                    "status_code": status_code,
                    "model": client.model,
                    "url": client.url,
                },
                ensure_ascii=False,
            )
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - command reports provider/schema status.
        print(
            json.dumps(
                {
                    "ok": False,
                    "stage": "translate_segment",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "model": client.model,
                    "url": client.url,
                },
                ensure_ascii=False,
            )
        )
        return 1

    print(
        json.dumps(
            {
                "ok": True,
                "translation_status": result.get("translation_status"),
                "has_zh_tw_text": bool(result.get("zh_tw_text")),
                "zh_tw_text_length": len(result.get("zh_tw_text", "")),
                "model": client.model,
                "url": client.url,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
