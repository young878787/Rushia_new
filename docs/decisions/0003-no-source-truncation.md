# 0003 記憶視窗傳送完整來源文字

- 狀態：採用（`MEMORY_MAX_TOKENS` 環境變數被 [0010](0010-single-shared-model.md) 改為程式內的預設值）
- 日期：2026-07-21
- 來源：[計畫書](../plans/completed/2026-07-20_rushia_memory_rolling_window_consolidation_plan.md)「完整來源文字規則」；commit `1e5725d`。事後追溯（2027-01-01）

## 背景

prompt 原本把每段文字截在 500 字，重跑時會遺失長段落後半、ASR 原文或中文翻譯中的人物、時間、條件細節。

## 決定

1. 每個 eligible 片段完整傳送 `ja_raw_text`、`ja_text`、`zh_tw_text`。
2. token 上限由 client 設定（`MEMORY_MAX_TOKENS`）傳入，記憶整理路徑不寫死較小值。
3. provider 因 token 上限失敗時，整個視窗 fail closed。

## 後果

- 單次輸入較大；work artifact 保留原始與送出字數供對帳。
