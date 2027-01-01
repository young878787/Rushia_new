# Rushia Memory：上下文滑動視窗翻譯與模型設定拆分計劃

## 目標與範圍

本計劃只調整 `rushia_memory` 的翻譯呼叫與模型設定責任：

1. 每個目標 segment 的翻譯請求都帶入相鄰來源文字，不能再是單句獨立翻譯。
2. 模型設定拆成 `TRANSLATION_*` 與 `MEMORY_*`；兩者共用 OpenCode 金鑰與端點，但可各自選擇模型、thinking、timeout 與 token 上限。
3. 維持既有 bilingual artifact schema、每段一筆譯文、記憶整理的 15/10 rolling-window 契約、索引與固定 CLI 行為。

本次不重建既有 `data/translated/` 或 `data/memory/`，也不改動 `rushia_transcribe`、ASR、wiki context、memory item schema 或 LightRAG projection。

## 現況確認

- `build_bilingual_artifact()` 目前逐段呼叫 `translate_segment()`；請求只有目標段的 `ja_text` 和 `ja_raw_text`，沒有相鄰語境。
- 記憶整理已使用 15 segments、stride 10、overlap 5 的獨立 rolling windows；本次不重做此部分。
- CLI 目前只建立一個 `create_client_from_env()` client，翻譯與記憶整理都使用 `TRANSLATION_MODEL`，因此無法獨立配置記憶模型。

## 設計決策

### 翻譯滑動視窗

採用「每段一次輸出、窗口每次位移一段」的 contextual sliding window：每個目標段帶入前 2 段、目標段、後 2 段（最多 5 段）。邊界自然縮短；只有目標段需要產生譯文。

請求 payload 明確分成：

```json
{
  "target_segment": {
    "segment_index": 12,
    "ja_text": "目標原文",
    "ja_raw_text": "目標原始轉錄"
  },
  "context_segments": [
    {"segment_index": 10, "ja_text": "前文"},
    {"segment_index": 11, "ja_text": "前文"},
    {"segment_index": 12, "ja_text": "目標原文"},
    {"segment_index": 13, "ja_text": "後文"},
    {"segment_index": 14, "ja_text": "後文"}
  ]
}
```

system prompt 必須要求模型：以 context 只做消歧、代詞還原、斷句與語氣判讀；只輸出 `target_segment` 的 `zh_tw_text`；不得翻譯、摘要、合併或補寫其他 context segments。`glossary_hits` 繼續以目標段命中為準，避免非目標段詞彙干擾輸出。

此方式讓每個 segment 恰好產出一次，同時讓連續上下文隨目標位置平移；既不把多段譯文塞進一筆 artifact，也不增加跨段回寫或對齊風險。

### 模型設定

保留 provider 共用設定：

```text
OPENCODE_GO_API_KEY=
OPENCODE_GO_CHAT_COMPLETIONS_URL=https://opencode.ai/zen/go/v1/chat/completions
```

新增記憶整理專屬設定，並將 `.env.example`、README 一起說明：

```text
TRANSLATION_MODEL=deepseek-v4-flash
TRANSLATION_THINKING=disabled
TRANSLATION_TIMEOUT=180
TRANSLATION_MAX_TOKENS=4096
TRANSLATION_TEMPERATURE=0

MEMORY_MODEL=deepseek-v4-pro
MEMORY_THINKING=disabled
MEMORY_TIMEOUT=600
MEMORY_MAX_TOKENS=32768
MEMORY_TEMPERATURE=0
```

相容策略：`create_client_from_env()` 繼續代表翻譯 client；新增 `create_memory_client_from_env()`。未設定 `MEMORY_*` 時，memory client 回退至對應的 `TRANSLATION_*`，確保既有本機 `.env` 不會立刻失效。新的 `.env.example` 則明確提供兩組 key，促使後續設定不再依賴回退。

## 實作步驟

1. 在 `translation/artifacts.py` 依來源原始 selected-segment 順序規劃五段 context，傳入當前目標段的翻譯呼叫；artifact 仍只寫目標段的輸出欄位。
2. 在 `translation/opencode.py` 擴充 `translate_segment()` payload 和 prompt，加入 target/context 邊界，並新增共用建 client helper 與 `create_memory_client_from_env()`。
3. 在 `cli.py` 分別建立 translation 與 memory client；翻譯 failure 由前者 drain，memory-window failure 由後者 drain；`probe` 直接使用 memory client。
4. 更新 `.env.example`、本機 `.env` 的非敏感 model controls，以及 `rushia_memory/README.md`；不變動 API key 或 URL 值。
5. 擴充 focused tests：驗證中間段、首段與尾段窗口內容；驗證 prompt 僅要求目標輸出；驗證 memory client 讀取 `MEMORY_*` 與缺省回退；驗證 CLI 為兩個 stage 使用不同 client。

## 驗證與完成條件

1. `python -m unittest discover -s tests -p "test_rushia_memory*.py"` 通過。
2. 以 mock client 的 3 段與 5 段輸入檢查：中間目標含前後各兩段；首尾窗口正確裁切；每個目標仍恰有一次 `chat_json()`。
3. 檢查翻譯 request：`target_segment`、`context_segments`、`glossary_hits` 完整存在，輸出 schema 仍只有 `zh_tw_text` 與 `translation_status`。
4. 檢查 memory request：model/timeout/thinking/max tokens 優先讀 `MEMORY_*`，未設時才讀對應 `TRANSLATION_*`。
5. `python -m rushia_memory run --dry-run --limit-files 1 --no-progress` 與 `python -m rushia_memory validate` 通過，證明 artifact/index contract 未被改動。
6. 如本機 OpenCode 憑證可用，再執行一個檔案的 live smoke test，人工確認譯文只屬於目標段且上下文確實降低代詞與續句歧義；不在此計劃中批次重建舊資料。

## 風險與界線

- 五段視窗會增加每次請求輸入 token，但不增加翻譯 request 數；輸出 token 上限仍依目標段長度計算。
- context 僅供語意判讀，不能成為新增人名、事件或內容的依據；既有 anti-hallucination 和 `needs_review` 規則保持生效。
- 翻譯模型與記憶模型分離後，live run 可能因其中一組 provider 設定失敗；既有 failure artifact 會標明發生 stage，不應以另一階段成功掩蓋。
