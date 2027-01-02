# 0010 全專案共用單一模型

- 狀態：採用（取代 [0005](0005-split-translation-and-memory-models.md)；第 3、4 條被 [0011](0011-thinking-on-with-streaming.md) 修改）
- 日期：2027-01-02
- 來源：使用者 2027-01-02 的決定

## 背景

標點、翻譯、記憶、出題各有一組 provider、模型、thinking、逾時與 token 設定，還有多層相容回退，`.env` 難以維護。原本的 OpenCode API 也已停用。

## 決定

1. **單一模型**：只留 `MODEL_BASE_URL`、`MODEL_API_KEY`、`MODEL_NAME`，四個用途共用，不回退到舊變數。呼叫集中在 `rushia_model.py`。
2. **提供商**：先用遠端 vLLM（OpenAI 相容）；移除 Gemini 與 OpenCode。
3. **不用思考內容**：請求時關閉 thinking，後端再濾掉正文裡的 `<think>`；正文為空就算失敗，不拿 reasoning 欄位當答案。
4. **任務參數寫在程式**：逾時、輸出上限與溫度是任務特性，不放 `.env`。
5. ASR 與 LightRAG（含 embedding）的設定不變。

## 後果

- 無法讓單一階段換模型；要換就全部一起換。
- 模型改變後，舊的翻譯與記憶視窗產物不符合續跑契約，重跑時會重新產生。
- 記憶整理最多要求 32768 個輸出 token，vLLM 的 context 長度必須容得下。
