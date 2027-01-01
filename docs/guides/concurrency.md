# 非同步、併發與排程守則

給在本專案寫或審查排程、背景任務、串流、外部呼叫的人與 AI。由個人工具箱 `global/templates/concurrency.md` 產生，之後由專案自己維護。

## 1. 選哪種執行方式

先分清楚工作在等什麼，再選工具：

| 工作 | 例子 | Python | JS／TS | 注意 |
|---|---|---|---|---|
| 等網路或事件 | API 串流、WebSocket | `asyncio` | 原生 `async` | 任何一段卡住，整個事件迴圈都停 |
| 會阻塞的同步套件 | `requests`、讀寫大檔 | `asyncio.to_thread` | Worker Thread | 執行緒無法強制取消（S6） |
| 重運算 | 影像、音訊、壓縮 | `ProcessPoolExecutor` | Worker Thread | Python 執行緒受 GIL 限制，純 Python 運算不會變快 |
| 業務計算 | 規則判斷、資料轉換 | 一般同步函式 | 一般同步函式 | 不碰網路、檔案、計時器 |

不需要併發時，同步寫法就是正確寫法。不得為了「看起來比較快」把同步流程改成 `async`。

## 2. 規則

| 編號 | 規則 |
|---|---|
| S1 | **彼此獨立的 I/O 應同時執行**，不得在迴圈裡逐一 `await`。確實有前後相依時，在迴圈上方註解原因。 |
| S2 | **`async` 函式內不得有阻塞呼叫**：`time.sleep`、`requests`、同步讀寫檔、重運算。一律移到執行緒或行程。 |
| S3 | **併發與佇列必須有上限。** 佇列要寫明滿載時是等待、丟最舊，還是拒收。 |
| S4 | **每個外部呼叫必須明寫逾時**，並寫明逾時後重試、降級或放棄。重試必須有次數上限，並計入總時間。 |
| S5 | **不得用 `sleep` 輪詢或猜時間。** 等狀態用 `Event`、`Condition`、`Queue.get()` 或回呼。外部系統只能輪詢時，必須有總時限並註明原因。 |
| S6 | **背景任務必須有擁有者。** 由誰建立、何時取消、例外由誰處理都要說得出來。 |
| S7 | **共享狀態只由一個地方依序修改**；持有同步鎖時不得 `await`。 |
| S8 | **業務層只放同步純計算**，排程、併發與 I/O 集中在編排層。 |
| S9 | **不影響回傳結果的工作不得擋住主流程**：紀錄、通知、統計。 |

### 容易寫錯的地方

- **取消（S6）**：`task.cancel()` 停得了 `await`，停不了已在執行緒裡跑的工作。結果回來時先檢查是否已過期，過期就丟棄。
- **`CancelledError`（S6）**：清理後必須再拋出，不得吞掉；`except Exception` 抓不到它，清理寫在 `finally`。
- **`TaskGroup`（S1、S6）**：一個子任務拋例外，其他子任務會全部被取消。可降級的子任務必須自己處理例外並回傳降級結果。
- **`gather`／`Promise.all`（S3）**：數量固定時可以用；數量隨輸入變動時，必須加 `Semaphore`／`p-limit` 之類的上限。
- **逾時（S4）**：`urlopen(timeout=)` 限制的是每次連線與讀取，不是整個請求。需要總時限時，在外層用 `asyncio.timeout()`（JS 用 `AbortSignal.timeout()`）。
- **鎖（S7）**：跨執行緒用 `threading.Lock`，只包同步的短區段；同一個事件迴圈內的協程用 `asyncio.Lock`。

## 3. 先切依賴再寫程式

改動涉及兩個以上的外部呼叫或背景任務時，必須先列出這張表，確認後再實作：

| 階段 | 工作 | 依賴 | 方式 | 上限與逾時 | 失敗時 |
|---|---|---|---|---|---|
| 1 | … | 輸入 | 串行／併發／背景 | … | 中斷／降級／丟棄 |

審查時問三件事：

1. **假依賴**：B 沒有用到 A 的結果，為什麼排在 A 後面？
2. **關鍵路徑**：同一階段的耗時由最慢的工作決定，它的逾時與降級是什麼？
3. **副作用**：不影響回傳結果的工作，有沒有移到背景並寫明誰負責取消？

實作不得偏離表中的階段；同一階段的工作不得拆成迴圈逐一 `await`。

## 4. 自動檢查與人工審查

| 規則 | 自動檢查（Python） | 仍要人工看 |
|---|---|---|
| S1 | — | 迴圈內的 `await` 是否互相獨立 |
| S2 | ruff `ASYNC` | 透過自家函式間接阻塞、重運算 |
| S3 | `rule:queue-needs-maxsize`、`rule:executor-needs-max-workers` | 滿載策略、`gather` 數量 |
| S4 | `rule:urlopen-needs-timeout`、`rule:httpx-client-needs-timeout`、`rule:subprocess-needs-timeout` | SDK client、`Future.result()`、總時限 |
| S5 | `rule:no-sleep-polling`、ruff `ASYNC110` | 用單次 `sleep` 賭背景工作已完成 |
| S6 | ruff `RUF006` | 有保留參照但沒有取消或例外處理 |
| S7 | `rule:no-sync-lock-across-await`（以名稱含 `lock` 判斷） | 狀態是否只由一處修改 |
| S8、S9 | — | 全部 |

- JS／TS 用 ESLint：`no-await-in-loop`、`@typescript-eslint/no-floating-promises`、`@typescript-eslint/no-misused-promises`，由專案自己開啟。
- 確有理由要例外時，在該行上方寫 `# ast-grep-ignore: <規則 id>`，或行尾寫 `# noqa: <代碼>`，並註明原因。
- 放寬或移除規則等同改決策，先問使用者。

## 5. 測試

- **併發上限**：替身工作記錄「同時執行中的最大數量」，斷言等於預期值。不要只斷言總耗時，慢機器會誤判。
- **不用真的等**：用 `Event` 控制替身何時完成；時間由參數或假時鐘傳入。
- **取消與殘留**：排程中、執行中、完成後各取消一次；測試結束時 `asyncio.all_tasks()` 除了目前任務外必須為空。
- **阻塞偵測**：開發時設 `PYTHONASYNCIODEBUG=1` 與 `loop.slow_callback_duration = 0.05`；Node.js 用 `monitorEventLoopDelay`。
