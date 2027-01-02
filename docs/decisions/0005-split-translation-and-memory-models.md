# 0005 翻譯與記憶整理的模型設定分開

- 狀態：被 [0010](0010-single-shared-model.md) 取代
- 日期：2026-07-21
- 來源：[計畫書](../plans/completed/2026-07-21_rushia_memory_contextual_translation_and_model_split_plan.md)「模型設定」。事後追溯（2027-01-01）

## 背景

CLI 只建立一個 client，翻譯與記憶整理都吃 `TRANSLATION_MODEL`，無法分別配置。

## 決定

1. `TRANSLATION_*` 與 `MEMORY_*` 分開設定，共用 OpenCode 金鑰與端點。
2. 未設定 `MEMORY_*` 時回退到對應的 `TRANSLATION_*`，既有 `.env` 不會失效。

## 後果

- 兩個階段可能只有一個因設定錯誤而失敗；failure artifact 標明發生階段。
