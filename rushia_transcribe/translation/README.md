# translation/

## 目的

翻譯階段採用獨立 post-process 方式，不接入主 ASR pipeline：

```
data/{stem}.json
  → translation pipeline
  → data/{stem}.zh.json 或 data/{stem}.bilingual.json
```

## 設計考量

- 翻譯失敗不影響 ASR 轉譯結果
- 可重複調整 prompt，不需重跑音訊
- 可用不同 provider 或模型批次比較
- 未來字幕格式、雙語對齊、摘要整理可沿用同一份 final transcript

## 預計接入時機

待以下條件滿足後，再評估是否加入主 queue pipeline：
1. 翻譯 provider contract 穩定
2. 雙語 JSON schema 確定
3. 與 punctuation 階段的優先序關係明確
