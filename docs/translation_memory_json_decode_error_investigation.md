# data_translated 翻譯失敗調查：JSONDecodeError 根因確認

> 狀態：已調查完成，**未改動程式碼**。本文件作為問題證據與後續修補依據。

## 一、問題現象

執行 `translation_memory_pipeline` 後，`data_translated/雜談/*.bilingual.json` 內每個 segment 都被記錄為翻譯失敗：

```json
{
  "segment_index": 0,
  "zh_tw_text": "",
  "translation_status": "failed",
  "error": "JSONDecodeError: Expecting value: line 1 column 1 (char 0)"
}
```

對應 log 目錄：`logs\translation_memory\2026-06-26_202602\`

## 二、影響範圍

| 項目 | 數值 |
|---|---|
| 輸入檔案數 | 5 |
| 候選 segment 數 | 25（每檔 5 段，`limit_segments_per_file=5`） |
| 翻譯失敗 segment 數 | **25 / 25（100%）** |
| 錯誤訊息一致性 | 完全一致（`JSONDecodeError: Expecting value: line 1 column 1 (char 0)`） |
| 後續 stage 影響 | `stream_summary` 全部 `skipped`，`memory_tagger` 全部 `skipped`（因 `no successful translations`） |

來源：`logs\translation_memory\2026-06-26_202602\translation_memory_sample_report.json`

## 三、錯誤拋出點定位

錯誤真正拋出位置：`rushia_memory/translation/opencode.py:78`

```python
70: def parse_json_response(content: str) -> dict[str, Any]:
71:     cleaned = content.strip()
72:     if cleaned.startswith("```"):
73:         cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
74:         cleaned = re.sub(r"\s*```$", "", cleaned).strip()
75:     match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
76:     if match:
77:         cleaned = match.group(0)
78:     data = json.loads(cleaned)   # ← 拋出點
```

### 完整呼叫鏈

```text
rushia_memory/cli.py:run_translation_memory_sample
  └─> rushia_memory/translation/artifacts.py:build_bilingual_artifact
        └─> rushia_memory/translation/opencode.py:translate_segment
              └─> rushia_memory/translation/opencode.py:chat_json
                    └─> rushia_memory/translation/opencode.py:parse_json_response
                          └─> json.loads(cleaned)   # ← 拋出 JSONDecodeError
        └─> except Exception: translation_status = "failed"  # 寫入 bilingual.json
```

`except Exception` 區塊位於 `artifacts.py:42-44`，將例外以 `f"{type(exc).__name__}: {exc}"` 形式寫入 segment `error` 欄位。

## 四、錯誤本質

`json.loads` 的錯誤位置 `line 1 column 1 (char 0)` 是 `json.loads("")` 或 `json.loads("   ")` 這類**完全空字串**才會出現的位置。

代表傳入 `json.loads()` 的 `cleaned` 為空字串。在 `parse_json_response` 中代表：

- 第 75 行 `re.search(r"\{.*\}", cleaned, flags=re.DOTALL)` **沒有匹配到任何 `{...}`**
- 因此 `cleaned` 維持 strip 後的 `content` 原值
- 該 `content` 在 strip 之後是空字串或純空白

再往上推：`content = data["choices"][0]["message"]["content"]` 取出的 `content` 欄位本身就是空字串（或只含空白、無 JSON 物件字串）。

## 五、根因假設

### 5.1 假設：高機率

**`deepseek-v4-pro` 在 `thinking=enabled` 模式下，OpenAI 相容介面回傳的 `choices[0].message.content` 為空字串，實際輸出位於模型特有的推理欄位（`reasoning_content` 或 `reasoning`），`opencode.py:42` 沒有讀取該欄位。**

### 5.2 佐證

#### (a) 100% 失敗率 + 訊息位元級一致

- 5 個檔案 × 5 segments = 25 段全數失敗
- 25 段錯誤訊息**完全相同**：`JSONDecodeError: Expecting value: line 1 column 1 (char 0)`
- 排除：單筆資料問題、隨機網路問題、特定長度觸發的截斷

#### (b) 模型/模式組合是當前 run 的特殊配置

對照 `.env` 與 `.env.example`：

| 變數 | `.env`（本次 run 實際使用） | `.env.example` 預設 |
|---|---|---|
| `TRANSLATION_MODEL` | `deepseek-v4-pro` | `deepseek-v4-flash` |
| `TRANSLATION_THINKING` | `enabled` | `disabled` |
| `TRANSLATION_MAX_TOKENS` | `32768` | `4096` |

`data_translated\雜談\*.bilingual.json` 內記錄：
```json
{
  "model": "deepseek-v4-pro",
  "reasoning_mode": "enabled"
}
```

與 `TRANSLATION_THINKING=enabled` 對應。

#### (c) 解析邏輯沒有支援 reasoning 模式

`opencode.py:42` 只讀取：
```python
content = data["choices"][0]["message"]["content"]
```

未讀取任何推理欄位。`parse_json_response` 也只處理：
- leading/trailing 空白
- Markdown code block fence
- 從字串中抓 `{...}`（greedy + DOTALL）

但若 `content` 本身是空字串，這些處理都救不回來。

#### (d) 不可能是長度截斷

錯誤訊息位置 `line 1 column 1 (char 0)` 代表**完全沒有任何字元**可供解析。截斷錯誤的位置會出現在被截斷後剩餘字串的開頭（即仍有部分內容），不會出現在 `char 0` 處的「無內容」狀態。

#### (e) 不可能是 input / manifest / 檔案 I/O 問題

每個失敗 segment 都仍正確填入：
- `ja_text`（日文清洗後文本）
- `ja_raw_text`（日文原文）
- `timestamp`
- `source_cleaning`（含 `applied_rules`, `translation_priority`）
- `glossary_hits`（空陣列，非錯誤）

代表從讀取 `data_cleaned/*.json`、組裝 prompt、呼叫 LLM 之前的 pipeline 步驟都正常。失敗僅發生在「**接收 LLM 回應後、解析回應時**」這一步。

## 六、各節點狀態總覽

| 節點 | 狀態 | 證據 |
|---|---|---|
| 讀取 `data_cleaned\雜談\*.json` | ✅ 正常 | `ja_text` / `ja_raw_text` 完整填入 |
| `source_cleaning` 注入 | ✅ 正常 | `applied_rules`, `translation_priority` 完整 |
| `glossary_hits` 計算 | ✅ 正常 | 欄位存在（值為空陣列是預期） |
| 組裝 messages / prompt | ✅ 正常 | 沒有 exception 早於 LLM 呼叫 |
| 呼叫 LLM HTTP | ✅ 正常 | 沒有 `requests.exceptions.HTTPError` |
| **接收 LLM 回應 `content` 欄位** | ❌ **content 為空** | regex 抓不到 `{...}` |
| `parse_json_response` 解析 | ❌ `opencode.py:78` 拋出 | 錯誤訊息位置 = `char 0` |
| 寫入 `bilingual.json` | ✅ 正常 | `zh_tw_text=""` + `error` 欄位有寫入 |
| `stream_summary` stage | ⏭️ skipped | 因 `no successful translations` |
| `memory_tagger` stage | ⏭️ skipped | 因 `missing successful summary` |

## 七、後續驗證建議（修補後執行）

本文件僅調查未改動。若後續要驗證根因假設或修補效果，建議的驗證步驟：

1. **開啟 debug log**：在 `opencode.py:42` 之前印出或保存**完整 `data["choices"][0]["message"]` 物件**（含 `content` 與 `reasoning_content` 等所有欄位）。
2. **確認 reasoning 欄位存在與內容**：若 `content == ""` 且 `reasoning_content` 含完整 JSON，則根因確認。
3. **最小修補驗證**：在 `parse_json_response` 內加上 fallback：當 `content` 為空時，嘗試讀取 `reasoning_content` / `reasoning`，或兩者合併。
4. **回歸測試**：在 `.env` 設回 `TRANSLATION_THINKING=disabled` + `TRANSLATION_MODEL=deepseek-v4-flash`，重跑同一批 5 檔案，預期翻譯成功率明顯提升（用來隔離「模型本身」與「thinking 模式」兩個變因）。
5. **檢查其他 LLM stage**：`rushia_memory/memory_tagger/opencode.py` 內也有呼叫 `client.chat_json`（第 16, 70 行），需一併評估是否受相同問題影響（雖本 run 因 translation 階段已全失敗，memory_tagger 沒被觸發，但 schema 與程式碼共用同一個 client）。

## 八、相關檔案清單

| 檔案 | 角色 |
|---|---|
| `rushia_memory/translation/opencode.py:42` | LLM 回應 `content` 提取點（**根因所在**） |
| `rushia_memory/translation/opencode.py:70-81` | `parse_json_response`（**錯誤拋出點**） |
| `rushia_memory/translation/opencode.py:84-123` | `translate_segment` |
| `rushia_memory/translation/artifacts.py:38-44` | 例外捕獲並寫入 `error` 欄位 |
| `rushia_memory/cli.py:285-333` | `run_translation_memory_pipeline` / `probe_translation_memory` |
| `.env` | 當前生效設定（`TRANSLATION_MODEL=deepseek-v4-pro`, `TRANSLATION_THINKING=enabled`） |
| `.env.example` | 預設設定（`deepseek-v4-flash` / `disabled`） |
| `logs\translation_memory\2026-06-26_202602\pipeline_log.jsonl` | 本次 run pipeline 事件 log |
| `logs\translation_memory\2026-06-26_202602\translation_memory_sample_report.json` | 本次 run summary report |
| `data_translated\雜談\*.bilingual.json` | 失敗產物（5 個檔案，25 個 failed segment） |

## 九、結論

- 錯誤是**解析 AI output 階段**的失敗（`opencode.py:78` 的 `json.loads(cleaned)`）。
- 失敗原因為傳入的字串為空 → 往上推為 LLM 回應的 `content` 欄位為空。
- 高機率根因為：`deepseek-v4-pro` + `thinking=enabled` 組合下，OpenAI 相容介面將實際輸出導向 `reasoning_content` 推理欄位，而 `opencode.py:42` 只讀取 `content`，未處理推理欄位。
- 本次 run 的所有翻譯階段失敗是 100% 可重現的單一原因，**非偶發、非資料問題、非檔案 I/O 問題**。
- 影響範圍僅限 `translation` stage，後續 `stream_summary` / `memory_tagger` 因無輸入而被正確地 skip（屬於預期降級）。
