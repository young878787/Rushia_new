# 0011 共用模型用 Muse Glimmer 1.5，開啟思考並以串流接收

- 狀態：採用（修改 [0010](0010-single-shared-model.md) 第 3、4 條）
- 日期：2027-01-02
- 來源：使用者 2027-01-02 的決定；[官方建議設定](https://dev.meta.ai/docs/muse-glimmer/settings)

## 背景

這個模型固定會思考，送 `enable_thinking: false` 仍會產生思考內容。當天對端點實測：

- 標點沿用舊輸出上限（約 460 token）：全部被思考用光，正文是空的。
- 記憶整理一個 15 段視窗：非串流約 125 秒後被端點前的 Cloudflare 切斷（524）。

## 決定

1. **思考用模型預設強度**：不送 `enable_thinking` 或 `reasoning_effort`。後端仍只取正文，並濾掉殘留的 `<think>`。
2. **思考另留額度**：各任務的 `max_tokens` 只算答案，送出時再加 `THINKING_MAX_TOKENS`。
3. **取樣用官方建議**：temperature 1.0、top_p 0.95、top_k 64，各任務一致。
4. **以串流接收**：沒收到結束原因就算失敗，不發布半截內容。

## 後果

- 溫度不再是 0，同一份來源重跑的文字會有差異。
- 每次請求都要等思考，批次處理比不思考的模型慢。
