#!/usr/bin/env python3
"""
日文雜談音檔批次轉譯 Pipeline

使用方式：
    python transcribe_pipeline.py
    python transcribe_pipeline.py --audio "data/audio/wav/某檔案.wav"
    python transcribe_pipeline.py --force
    python transcribe_pipeline.py --base-url http://localhost:8000
    python transcribe_pipeline.py --vllm-concurrency 3 --vllm-max-retries 1 --punctuation-concurrency 3 --punctuation-max-retries 2

實作已模組化至 rushia_transcribe/ 套件。
"""

from rushia_transcribe.cli import main

if __name__ == "__main__":
    main()
