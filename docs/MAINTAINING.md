# tw-etf-pages 交接手冊（給接手的 Grok Bot）

> 撰寫日期：2026-12-01（台灣時間，UTC+8）。依當時 repo 現況重寫，取代 2026-11-26 舊版。舊版未涵蓋策略頁第三～五批、新聞 workflow 後來的失敗模式，且平日 18:47 巡檢 prompt 已過時（不可再用「有沒有成功的 run／Last-Modified」當更新標準）。
> 讀者：另一個 Grok Bot 帳號，要接手維護本站。
> 語言：與使用者溝通一律用**繁體中文（台灣用語）**，簡短、不編造數據。本文件時間除非另標，皆為台灣時間（UTC+8）。

| 項目 | 內容 |
|---|---|
| 專案 | 台灣主動式／被動式 ETF **每日持股異動**靜態報告（不是股價報表），另附大盤指標、籌碼、新聞、投信首次買超，以及 17 個策略頁 |
| Repo | https://github.com/solymx/tw-etf-pages（公開，`main`，**無分支保護**） |
| 正式站 | https://solymx.github.io/tw-etf-pages/（GitHub Pages，Source = GitHub Actions） |
| 技術 | Python ≥ 3.11、Jinja2 靜態輸出；資料以 JSON 存回 git。Node.js 20 僅元大（yuanta）抽取用 |
| Secrets | **不需要任何自訂 Secrets**（只用內建 `GITHUB_TOKEN`；資料來源皆為公開端點） |
| 觀察清單 | 32 檔（21 檔主動型＋11 檔被動型），見 §1.3 與 `config.yaml` |

接手後請先做 §10 檢查清單：GitHub 授權、重建三個 routines、跑一次健康檢查。

---

## 1. 專案概觀

### 1.1 目的

使用者（GitHub `solymx`）要每天看主動式／被動式 ETF 的**持股變化**：第一次買、加碼（含連續天數）、減碼（含連續天數）、全部出清。網站就是產品；追蹤到的內容都要上 GitHub Pages，不是只在聊天裡貼報告。

刻意不做：AUM、申贖張數、淨買超金額、處置預估（無可靠公開來源，不造假）。每個判斷都要標「不構成投資建議」。

### 1.2 目錄結構

```
tw-etf-pages/
├─ .github/workflows/
│  ├─ update.yml            # 「Update ETF holdings」平日全面更新＋週六籌碼＋手動 dispatch
│  └─ news.yml              # 「Update Taiwan finance news」每日 07:00＋週六日 17:00
├─ config.yaml              # 觀察清單、占位政策、fetch 參數、路徑
├─ pyproject.toml / requirements.txt
├─ README.md                # 使用說明（部分排程句子已過時，見 §9）
├─ docs/BACKFILL.md         # 各投信能否回補歷史
├─ docs/MAINTAINING.md      # ← 本文件
├─ ref.html                 # 使用者提供的參考頁（PressPlay 文章 SingleFile）；routine 用來找尚未支援的 ETF
├─ samples/                 # 離線 dry-run／單元測試用的發行人 Excel／JSON
├─ scripts/dry_run.sh
├─ src/tw_etf_pages/        # 主程式（CLI：dry-run / run / render / chips / sitc / news）
│  ├─ pipeline.py           # dry_run / run_live / run_chips；單檔失敗不讓整輪掛掉
│  ├─ fetch.py / parse.py / compare.py / render.py
│  ├─ strat_intro.py        # 各策略頁「策略介紹」5 段文字
│  ├─ strat_render.py       # 策略抓取＋渲染＋首頁總覽卡
│  └─ templates/            # index / etf / chips / news / sitc / taiex_kd / strat_*.html
├─ tests/                   # 目前約 142 個測試函式（pytest；pytest 不在 requirements，需另行安裝）
├─ data/
│  ├─ snapshots/{TICKER}/YYYY-MM-DD.json   # 持股歸檔主體
│  ├─ changes/{TICKER}/YYYY-MM-DD.json     # 異動報告
│  ├─ last_run.json                        # 最近一次 live pipeline 狀態（看 errors）
│  ├─ taiex/  margin/  vix/  chips/  derivatives/  sitc/  news/
│  ├─ strategy/                            # 各策略頁累積資料
│  └─ raw/                                 # 原始檔，gitignore
└─ site/                    # GitHub Pages 靜態輸出（進 git）
```

`data/raw` 不進 git。新增資料目錄時，**必須同步改** `update.yml` 的 `git add` 清單，否則隔天會消失。目前 holdings workflow 會 add：

`data/snapshots data/changes data/last_run.json data/taiex data/margin data/chips data/vix data/derivatives data/sitc data/news data/strategy site`

新聞 workflow 只 add：`data/news site`。

### 1.3 觀察清單（35 檔）

主動型 24 檔：`00981A`、`00988A`、`00991A`、`00418A`、`00403A`、`00404A`、`00992A`、`00405A`、`00406A`、`00407A`、`00410A`、`00980A`、`00985A`、`00999A`、`00982A`、`00984A`、`00993A`、`00400A`、`00401A`、`00987A`、`00408A`、`00994A`、`00995A`、`00996A`。

被動型 11 檔：`0050`、`0056`、`00713`、`00881`、`00878`、`00918`、`00919`、`00929`、`00939`、`00940`、`009816`。

完整中文名稱、issuer、`fund_code`、`source_page` 以 `config.yaml` 為準。

占位列政策（`config.yaml` → `placeholder`）：`shares ≤ 1000` 且 `weight_pct < 0.01` 仍寫進快照並標記 `is_placeholder`，但不進入四類異動表。

### 1.4 正式站頁面

| 類型 | 路徑 | 說明 |
|---|---|---|
| 首頁 | [index.html](https://solymx.github.io/tw-etf-pages/index.html) | 日報；錨點 `#part_overview`、`#part_kd`、`#part_margin`、`#part_vix`、`#part_chips`、`#part_water`、`#act_{TICKER}` |
| ETF 明細 | `{TICKER}.html` | 異動表、近 20 天趨勢（`#trend`）；統一系可有 `#futures`，中信可有 `#options`。`?date=YYYY-MM-DD` 切異動日（下拉最多 10 天，`CHANGE_HISTORY_MAX_DAYS`） |
| 籌碼 | [chips.html](https://solymx.github.io/tw-etf-pages/chips.html) | ETF 持股 × 千張大戶籌碼週對照 |
| 大盤 | [taiex-kd.html](https://solymx.github.io/tw-etf-pages/taiex-kd.html) | KD；融資維持率 `#margin`；台版 VIX `#vix` |
| 新聞 | [news.html](https://solymx.github.io/tw-etf-pages/news.html) | 今日台灣財經新聞標題清單（不轉載內文） |
| 投信 | [sitc-first-buy.html](https://solymx.github.io/tw-etf-pages/sitc-first-buy.html) | 投信首次買超 |

策略頁（皆由 `strat_render.py` 產出）與首頁 `#part_overview`：

| 編號 | 頁面 | 總覽標題 |
|---|---|---|
| ① | [revenue.html](https://solymx.github.io/tw-etf-pages/revenue.html) | 月營收大盤溫度計 |
| ② | [dividend-lowvol.html](https://solymx.github.io/tw-etf-pages/dividend-lowvol.html) | 高殖利率＋低波動（見下） |
| ③ | [futures-pc.html](https://solymx.github.io/tw-etf-pages/futures-pc.html) | 外資期貨＋P/C 合計分數 |
| ④ | [sbl.html](https://solymx.github.io/tw-etf-pages/sbl.html) | 借券賣出（大盤） |
| ⑤ | [52week.html](https://solymx.github.io/tw-etf-pages/52week.html) | 52 週新高（大盤） |
| ⑥ | [buyback.html](https://solymx.github.io/tw-etf-pages/buyback.html) | 庫藏股買回（月件數） |
| ⑦ | [insider.html](https://solymx.github.io/tw-etf-pages/insider.html) | 內部人轉讓申報 |
| ⑧ | [attention.html](https://solymx.github.io/tw-etf-pages/attention.html) | 注意股（過熱度） |
| ⑨ | [cb.html](https://solymx.github.io/tw-etf-pages/cb.html) | 可轉債供給（風險） |
| ⑩ | [dilution.html](https://solymx.github.io/tw-etf-pages/dilution.html) | 現增稀釋（風險） |
| ⑪ | [lottery.html](https://solymx.github.io/tw-etf-pages/lottery.html) | 樂透股（投機熱度） |
| ⑫ | [regime.html](https://solymx.github.io/tw-etf-pages/regime.html) | 震盪盤判定器（含定期定額提示） |
| ⑬ | [option-seller.html](https://solymx.github.io/tw-etf-pages/option-seller.html) | 賣方風險燈號 |
| ⑭ | [futures-hedge.html](https://solymx.github.io/tw-etf-pages/futures-hedge.html) | 小台／微台 Beta 避險 |
| ⑮ | [inverse-etf.html](https://solymx.github.io/tw-etf-pages/inverse-etf.html) | 00632R 反向 ETF 耗損 |
| ⑯ | [protective-put.html](https://solymx.github.io/tw-etf-pages/protective-put.html) | 買方保護性賣權 |
| ⑰ | [trend-filter.html](https://solymx.github.io/tw-etf-pages/trend-filter.html) | 大盤均線濾網 |

**② 不是編號卡。** `strat_render.py` 的 `cards` 只放 ①、③～⑰（16 張）。② 是防守型、不判斷大盤方向，首頁總覽底下用「另：」一行連到 `dividend-lowvol.html`（`templates/index.html`）。

### 1.5 本機指令

每次工作請**重新 clone**（不要依賴可能沒有 `.git` 的舊工作目錄）：

```bash
git clone https://github.com/solymx/tw-etf-pages.git && cd tw-etf-pages
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pytest
pip install -e .

pytest -q
python -m tw_etf_pages dry-run     # 離線，用 samples/ 產生 site/
python -m tw_etf_pages render      # 只用現有 data/ 重繪 site/
python -m tw_etf_pages run -v      # 線上全面更新（元大需要 node）
python -m tw_etf_pages chips       # 只更新千張大戶籌碼並重繪
python -m tw_etf_pages sitc        # 只更新投信首次買超並重繪
python -m tw_etf_pages news        # 只更新新聞並重繪
python -m http.server -d site 8000
```

`run` 會改 `data/` 與 `site/`。只想看輸出時用 `render` 或 `dry-run`，不要把測試用的 `run` 結果直接 commit，除非你明確要補資料。

`run_live`（也就是 holdings 的平日路徑）依序嘗試：各 ETF 持股、KD、融資維持率、VIX、中信衍生品、籌碼、投信首次買超、策略頁、新聞，然後整站 render。每一塊都有 try/except，單項失敗只記 log／`last_run.json.errors`（errors 只收集 ETF 持股失敗），不讓整輪掛掉。

---

## 2. 接手前置

GitHub Actions **不靠 bot 也會自己跑**（排程＋workflow 內 commit／deploy）。Bot 要做的是：排程漏跑時補觸發、巡檢 ref.html、晚上補融資、週六確認籌碼頁、加 ETF／策略頁、修故障。

新帳號的 bot 需要能操作這個 repo：

1. **同一個 GitHub 帳號 `solymx`**：在新的 Grok Bot 帳號連上 GitHub，用 `solymx` 登入（`gh auth login`），確認 `gh` 能讀寫 `solymx/tw-etf-pages` 並觸發 workflow（token 需含 `repo`、`workflow`）。
2. **若是另一個 GitHub 使用者**：請使用者把該帳號加進 `solymx/tw-etf-pages` 當 collaborator，並給予足夠的 **Contents、Actions、Pages** 權限（要能 push、`workflow_dispatch`、看 run log）。Pages 環境是 `github-pages`。

Routines、記憶、skills、以及舊帳號裡的隊友 bot（「台股投資策略研究」）**不會跟著搬家**，必須在新帳號重建或改由使用者轉交（見 §5、§7）。

舊帳號曾因 Grok Bot 用量用完（2026-11-14～11-16）導致 routine 沒跑。新帳號也要確認方案額度。

---

## 3. Workflows

兩個 workflow 共用 concurrency group `pages-update`，`cancel-in-progress: false`（不會取消正在跑的）。權限皆為 `contents: write`、`pages: write`、`id-token: write`。Job 都是 `ubuntu-latest`、Python 3.11；holdings 另裝 Node.js 20。

### 3.1 `Update ETF holdings`（`.github/workflows/update.yml`）

| 觸發 | cron（UTC） | 台灣時間 | 行為 |
|---|---|---|---|
| 平日 | `0 9 * * 1-5` | 17:00 | `python -m tw_etf_pages run`（全面更新，含平日 17:00 新聞） |
| 週六 | `0 4 * * 6` | 12:00 | `python -m tw_etf_pages chips`（只更新千張大戶籌碼，再重繪） |
| 手動 | — | — | `workflow_dispatch`，`mode`＝`run`（預設）或 `chips` |

步驟：checkout → setup-python → setup-node → 安裝依賴 → 執行 → 有變更才 commit（`chore: update ETF holdings snapshots …`）→ `git pull --rebase` → `git push` → `configure-pages@v5` → `upload-pages-artifact@v3`（path `site`）→ `deploy-pages@v4`。

手動觸發：

```bash
gh workflow run "Update ETF holdings" --repo solymx/tw-etf-pages
# 只跑籌碼：
gh workflow run "Update ETF holdings" --repo solymx/tw-etf-pages -f mode=chips
```

### 3.2 `Update Taiwan finance news`（`.github/workflows/news.yml`）

| 觸發 | cron（UTC） | 台灣時間 | 行為 |
|---|---|---|---|
| 每天 | `0 23 * * *` | 07:00 | `python -m tw_etf_pages news` |
| 週六日 | `0 9 * * 0,6` | 17:00 | 同上 |
| 手動 | — | — | `workflow_dispatch` |

**平日 17:00 的新聞不走這個 workflow**，而是包含在 holdings 的 `run_live` 裡。新聞 workflow 沒有裝 Node.js（不需要）。

步驟與 holdings 類似：checkout → setup-python → 安裝依賴 → `python -m tw_etf_pages news`（抓新聞再 `render_site`）→ 有變更才 commit（`chore: update Taiwan finance news …`）→ `git pull --rebase --autostash` → `git push`（失敗最多再試 3 次）→ 部署 Pages。

`git add` 必須包含 `data/news`、`data/strategy`、`data/changes`、`site`。因為 `render_site` 會改寫已追蹤的策略 JSON（尤其是 `data/strategy/52week/trend.json` 與 `lottery/trend.json`，每次都會寫入新的 `updated_at`），也可能補寫 `data/changes`。2026-11-27 至 11-30 的排程失敗，就是只 `git add data/news site`，接著 `git pull --rebase` 被未暫存變更擋住。

### 3.3 重要：push 程式碼不會自動部署

兩個 workflow 都**沒有** `on: push`。你 push 到 `main` 之後，必須再 `gh workflow run`（或等下一次排程）才會部署。Holdings／新聞 run 自己在同一個 job 裡 commit 資料並部署，那是例外。

---

## 4. 已知坑

1. **GitHub cron 常延遲數小時，有時直接漏跑。** 例如 17:00 的排程可能到晚上甚至隔天凌晨才開始。這是平台行為，也是 §5.A 18:47 巡檢存在的原因。
2. **Push 不會自動部署**，要手動 dispatch（見 §3.3）。
3. **部署偶發 `No artifacts named github-pages`。** 同一 job 裡 `upload-pages-artifact` 已顯示上傳成功，接著 `deploy-pages` 卻查不到 artifact（最終一致性）。與程式內容無關。重新 `gh workflow run` 即可，最多 3 次。資料通常已先 commit／push，只是 Pages 沒跟上。
4. **Push 前先 `git pull --rebase`，並避開正在進行的 run。** 兩個 workflow 都會 push `site/` 等生成檔，同時 push 容易 rebase 衝突。撞車時重跑通常即可。
5. **對外請求要有間隔。** `strategy_common.py` 的 `HOST_SPACING`：`www.twse.com.tw`、`mopsov.twse.com.tw` ≥ 5 秒；`www.tpex.org.tw`、`www.taifex.com.tw` ≥ 3 秒。`strat_regime.py` 回補每月 `MI_5MINS_HIST` 另加 ≥ 15 秒。`sitc_first_buy.py` 自己用 2.5 秒間隔。不要對證交所／公開資訊觀測站／期交所打太密。
6. **GitHub runner 上 TAIFEX openapi 可用，但 `futContractsDateDown` 常回 HTML**（不是 Big5 CSV）。`strat_futures.py` 仍會先試歷史下載，失敗就寫進 `fetch_errors`，再靠 openapi 補最新約一個月。本站自存 `data/strategy/futures/series.json`。
7. **證交所當天融資資料在 17:00 時常還沒公布**，所以維持率常常停在前一交易日。由 §5.B 21:30 routine 補。`NoData` 是正常情況，融資抓失敗只記原因，不要讓整站掛掉。
8. **判斷「今天持股有沒有更新」，看網站上多數主動 ETF 的「資料日」是不是今天（台灣日期）。** 不要看「今天有沒有任何成功的 run」，也不要只看 `Last-Modified`。白天手動部署、或只改策略頁的 run，都不算持股已更新。這是 2026-11-27 的實務教訓：當天 17:00 cron 沒跑，18:47 巡檢若只看「今天有成功 run」會把中午的手動／策略頁部署誤當成已更新。
9. **workflow 綠燈 ≠ 每檔都成功。** 看 `data/last_run.json` 的 `errors`。多檔同時失敗且 issuer 是 fubon／ctbc／nomura／allianz／jpm／taishin／fsitc／mega／ab 時，先懷疑 `zdsetf.com`。
10. **部分 ETF 權重可能為 0**：zdsetf 對部分主動檔（例如曾出現在 00400A、00401A）`weight_pct` 為 null。已知限制。

健康檢查（「沒更新」或接手時先跑）：

```bash
git clone https://github.com/solymx/tw-etf-pages.git && cd tw-etf-pages
gh run list --workflow update.yml --repo solymx/tw-etf-pages -L 10
gh run list --workflow news.yml --repo solymx/tw-etf-pages -L 10
gh run view <run-id> --repo solymx/tw-etf-pages --log-failed
curl -sI https://solymx.github.io/tw-etf-pages/ | grep -iE 'HTTP/|last-modified'
# 以頁面上各主動 ETF「資料日」為準，不是 Last-Modified
curl -s https://solymx.github.io/tw-etf-pages/index.html | grep -E '資料日|產生時間'
cat data/last_run.json     # errors 應為 []
```

---

## 5. 需要在新帳號重建的例行檢查

這三個是舊帳號的 Grok Bot routines，**不會自動出現在新帳號**，必須自行建立，排程用台灣時間。沒事（成功且無需通知、或資料已是最新／尚未公布）就保持安靜；只有失敗、或規定要回報的成功，才用繁體中文簡短回覆。

工作目錄請每次重新 `git clone`（或用 `gh --repo solymx/tw-etf-pages`），不要假設某個本機路徑一直可用。

以下為重建時應使用的 prompt 原文。

### 5.A 「ref.html 待支援 ETF 巡檢」（平日 18:47）

- 排程：每個平日 18:47（台灣時間）
- 舊帳號 folder id（僅供對照）：`ref-html-etf`

```text
每個平日 18:47（台灣時間）做兩件事，對象是 solymx/tw-etf-pages（每次重新 clone，或用 gh --repo）。

1. 更新保險：判斷標準是「網站上的 ETF 持股資料日是不是今天」，不是看今天有沒有任何成功的 run，也不是看 Last-Modified；白天手動部署、或修改策略頁的 run 都不算。抓 https://solymx.github.io/tw-etf-pages/index.html，看各 ETF 的「資料日」：大多數主動 ETF 的資料日已經是今天（台灣日期），才算更新過。還沒有的話：如果有正在跑的 "Update ETF holdings" run，就等它跑完；沒有的話，就用 `gh workflow run "Update ETF holdings" --repo solymx/tw-etf-pages` 觸發，等它跑完。遇到 "No artifacts named github-pages" 就重新觸發，最多 3 次。最後確認 Pages 回 HTTP 200，而且資料日是今天。成功就不用通知用戶；失敗的話查 log、能修就修，然後用繁體中文簡短回報。如果是 push 被拒絕這種撞車，重跑一次即可。

2. ref.html 巡檢：拉最新的 main，把 ref.html 提到的主動型與被動型 ETF 跟 config.yaml 比對。顏色碼、日期、文章 ID、base64 字串都不是 ETF，不要算進去。沒有缺口就保持安靜；有缺口就一次只補一檔，接進現有的抓資料流程，推上去、觸發部署、驗證 Pages，最後用繁體中文回報。
```

巡檢備註：顏色碼、日期、文章 ID、base64 不要當成 ETF（例如曾誤判 `#003349`、`#00661a`、`0864A`、`000000`）。`#009816` 是真實代號（凱基台灣 TOP50），已在清單裡。截至本文件撰寫時，`ref.html` 對照 `config.yaml` 沒有待補缺口；若之後有，仍一次只補一檔。

### 5.B 「平日晚間融資維持率補更新」（平日 21:30）

- 排程：每個平日 21:30（台灣時間）
- 舊帳號 folder id（僅供對照）：`automation-1793979825200`

```text
每個平日 21:30（台灣時間）專門補更新 solymx/tw-etf-pages（正式站 https://solymx.github.io/tw-etf-pages/）的大盤融資維持率。原因：平日 17:00 那輪跑時，證交所當天融資資料通常還沒公布，網站上的維持率常停在前一交易日。做法：查證交所是否已公布「今天（台灣日期）」的融資資料。若已公布且網站／data 還沒有該日維持率，就抓取並寫入 data/margin、重算維持率與距 130% 距離，再安全部署到 Pages（每次重新 clone；push 前 pull --rebase、避開撞車；必要時觸發部署）。ETF 持股、KD、VIX、大戶籌碼等其他流程不要弄壞；融資抓失敗只記原因，不要讓整站掛掉。結果：成功且數值有更新時，用繁體中文極短回報最新日期、維持率、增減百分點、融資餘額變化，並附首頁連結；若今天資料還沒公布、或網站已經是最新，保持安靜。只有失敗才簡短說明原因。
```

`margin_ratio.CALL_LINE`＝130（個人帳戶整戶維持率低於 130% 追繳）。`update_margin` 每次最多補若干交易日，缺日重跑可補齊。

### 5.C 「週六 ETF 持股大戶籌碼對照」（每週六 16:56）

- 排程：每週六 16:56（台灣時間）
- 另：holdings workflow 週六 12:00 已會跑 `python -m tw_etf_pages chips`。這個 routine 用來在 cron 延遲或漏跑時補上，並在成功時極短回報。兩者都要保留。

```text
每週六更新 solymx/tw-etf-pages 的「ETF 持股 × 大戶籌碼週對照」頁面／區塊，讓用戶在 GitHub Pages 上追蹤，不是只在聊天裡貼報告。每次重新 clone，或用 gh --repo。範圍：從最新 config.yaml 與持股快照，彙整所有追蹤中主動／被動 ETF 持有的股票（去重）。大戶籌碼口徑（固定，並寫在頁面上）：優先「持股千張以上大戶」週增減；來源不可用才改次佳公開來源並註明。不要混用不一致口徑。以本週最新可取得交易日對照上一週，標增加／減少／持平與變化量。查不到標「無資料」，不編造。實作：把歷史與當週結果存進 data/，接進既有更新流程或週六可安全觸發的部署。push 前 pull --rebase，避開撞車；部署後確認正式站 HTTP 200 且看得到新內容。回報：成功時用繁體中文極短回覆，附 Pages 網址與一句整體偏增／偏減／混雜；失敗才詳說原因。這不是投資建議。
```

資料在 `data/chips/`（`latest.json`、`weeks/YYYYMMDD.json`），頁面是 `chips.html`。明顯變化門檻在 `chips.NOTABLE_PP`（0.5 個百分點）。

---

## 6. 新增 ETF 流程

使用者習慣：**一次只加一檔**（怕出問題）。被動型也一樣。

1. 確認發行人、官方持股揭露位置，以及是否出現在 `ref.html`。先看 `config.yaml` 既有 `issuer` 能不能沿用。
2. 查來源：
   - 先試 `https://zdsetf.com/api/etfs/{TICKER}/snapshot`。回 200 且 `holdings` 有股數 → 通常只需加 `config.yaml`；
   - 404（被動 ETF 多半如此）或沒有股數 → 找官方 API／頁面，仿照現有 `fetch_*` + `parse_*`。
3. 在 `config.yaml` 加上 `ticker`、`name`、`issuer`、`fund_code`、`source_page`。若是**新 issuer**，還要改：
   - `config.py`（issuer 註解）、`fetch.fetch_etf_holdings`（分派）、`pipeline._parse_fetched`（kind → parser）、`parse.py`（標準 holding：`stock_code`／`stock_name`／`shares`／`weight_pct`／`is_placeholder`；略過現金／期貨／保證金）；
   - 加 `samples/` 一份真實回應與 `tests/test_{issuer}_{ticker}.py`（可參考 `tests/test_kgi_009816.py`）。
4. 本機只驗證這一檔（沒有單檔 CLI）：

   ```bash
   python - <<'PY'
   from tw_etf_pages.config import load_config
   from tw_etf_pages.pipeline import process_etf
   from tw_etf_pages.render import render_site
   cfg = load_config()
   print(process_etf(cfg, cfg.etf("00xxxA"))["snapshot"]["as_of_date"])
   render_site(cfg)
   PY
   pytest -q
   ```

5. 能回補就回補：復華（`fh`）可用帶日期的 Excel（見 `docs/BACKFILL.md`）。多數投信只能靠每天累積。`dry-run` 的 `_sample_map`（`pipeline.py`）是寫死的，新 ETF 不一定要補樣本。
6. commit 只放該檔相關變更；`git pull --rebase` → push → **手動觸發** `Update ETF holdings` → 確認 `https://solymx.github.io/tw-etf-pages/{TICKER}.html` 回 HTTP 200，且首頁清單有這檔。
7. 用繁中回報網址、資料來源、限制（例如「只有 1 天資料，要等下個交易日才有異動」）。

現有 issuer 怎麼抓（`fetch.fetch_etf_holdings`）：

| issuer | 代表代號 | 來源 |
|---|---|---|
| `uni` | 00981A、00988A、00403A、00939 | 官方 ezmoney Excel；失敗才 fallback zdsetf |
| `fh` | 00991A、00418A、00929 | 官方帶日期 Excel；失敗才 fallback zdsetf（被動 00929 zdsetf 不收錄） |
| `yuanta` | 0050、0056、00713、00940 | 官方持股比重頁 Nuxt SSR（需要 Node.js）；zdsetf 不收錄這些被動檔 |
| `uobam` | 00918 | 官方 PCF `WebSitePcfRequest`；zdsetf 404 |
| `kgi` | 00407A、009816 | 官方 Fund/Detail「持股比重」HTML；zdsetf 404 |
| `sinopac` | 00410A | 官方現金申購買回清單 HTML「股票」表（真實股數＋權重） |
| `cathay` | 00400A、00881、00878 | 官方 cwapi `GetETFDetailStockList`（完整持股＋股數，curl_cffi Chrome 偽裝，FundCode=EA／CR／CN）；失敗（含 Akamai 403）才改 zdsetf（僅 00400A 有；不會覆蓋已由官網歸檔的同日資料） |
| `capital` | 00992A、00982A；被動 00919 | 先試 zdsetf；失敗則官方 CFWeb `/api/etf/buyback`（被動 00919） |
| `ctbc` | 00406A、00995A | 官方公開申購買回清單 PCF etf/Buyback（完整持股＋股數＋權重，資料日＝公告日）；失敗才 fallback zdsetf；每日自動補齊缺漏，保留既有快照；停更記入 last_run.json errors |
| `fubon`、`nomura`、`allianz`、`jpm`、`taishin`、`fsitc`、`mega`、`ab` | 00405A、00980A 等 | **主來源就是 zdsetf.com 鏡像**（無穩定官方 Excel／CSV） |

新增市場指標或資料欄位時：不要污染股票異動管線；失敗不能弄壞整站；新資料目錄要寫進 `update.yml` 的 `git add`。

---

## 7. 策略頁流程

策略來源是使用者另一個 bot「台股投資策略研究」（舊帳號 id `cb13c7dd-2d2f-47cd-8112-8666c581a734`）。**只有使用者說 OK 之後**，研究 bot 才把規格交給維護 bot，寫進本站。不要自行發明新策略或改門檻。

該研究 bot 屬於舊帳號，新帳號預設沒有這個隊友。需要使用者在新帳號另建／授權，或由使用者把已核准的規格轉交給你。

### 7.1 檔案慣例

| 角色 | 位置 |
|---|---|
| 每日抓取步驟 | `strat_render.update_strategies`（各 `update_*` 獨立 try/except） |
| 渲染與總覽卡 | `strat_render.render_strategies`；頁面對應表見該檔 `pages` 元組 |
| 介紹文案 | `strat_intro.py` 的 `_RAW`／`INTROS`，key 對應頁面（如 `revenue`、`futures-hedge`） |
| 介紹版面 | `templates/_strategy_macros.html` 的 `strategy_intro(key)` |
| 各頁模板 | `templates/strat_*.html` → 輸出 `site/{slug}.html` |
| 共用 HTTP／標籤 | `strategy_common.py` |
| 日頻價格等 | `strategy_daily.py` → `data/strategy/prices` 等 |
| 資料 | `data/strategy/<主題>/` |

`pipeline.run_live` 會呼叫 `update_strategies` 再 `render_site`；`render_site` 再呼叫 `render_strategies`。策略失敗不能讓持股更新整輪失敗。

樂透股（`strat_lottery`）與保護性賣權（`strat_put`）目前沒有獨立的 `update_*`，渲染時從既有價格／選擇權資料組 view。

### 7.2 每頁必備

- 頁首「策略介紹」5 段。一般頁：1. 這是什麼 2. 為什麼可能有用 3. 怎麼看這頁 4. 證據 5. 限制與風險。避險頁（`schema: hedge`，目前為 futures-hedge、inverse-etf、protective-put、trend-filter）：1. 白話說明 2. 具體規則 3. 多空讀法 4. 證據與限制 5. 資料來源。
- 證據等級圖例：A 學術論文；B 第三方回測（數字出自該文，本站未重跑）；C 僅搜尋摘要或無出處。（`strat_intro.GRADE_LEGEND`／模板 `st-intro-legend`）
- 門檻要標 **研究值**／**經驗值**／**自算**，不要把研究論文的切點說成本頁已驗證。
- 每個判斷、頁尾都要有「不構成投資建議」（`strat_intro.DISCLAIM`；頁尾還有 `strategy_common.DISCLAIMER`）。

### 7.3 實作時

只實作使用者已 OK 的規格；用合法公開資料；數字進 `data/strategy/` 每日累積，不要事後編造歷史。做完後 push、手動 dispatch、驗證正式站 HTTP 200 且總覽卡／該頁內容正確，再用繁中回報網址。

---

## 8. 用戶偏好與規則

- 與使用者溝通用**繁體中文（台灣用語）**，簡短、溫暖、準確。
- **不編造數據。** 查不到就標「無資料」或說明來源不可用。
- 只用合法公開資料。不要把需要登入或非公開的來源接進來。
- **本專案的 repo push 已獲使用者同意**；其他遠端（別的 repo、對外發文、開票等）要先問。Push 前仍要 `git pull --rebase`，避開進行中的 Actions run，並在之後手動觸發部署。
- 網站才是產品：追蹤結果要寫上 Pages。
- 每個判斷都寫「不構成投資建議」。
- 一次只加一檔 ETF 或一項經使用者 OK 的策略。
- 融資、策略、新聞等附加流程失敗，不可弄壞 ETF 持股主流程。

---

## 9. 未解問題與過時文件

1. **新聞 workflow 排程失敗（已於 2026-12-01 修復）。** 2026-11-27 07:00 至 11-30 的每次排程都失敗（實際開跑常延遲到中午，例如 11/27 12:47 的 run `45941946581`，最後一次是 11/30 11:56 的 `46350118920`）。先前最後一次成功是 2026-11-26 21:07 台灣時間的手動 `workflow_dispatch`（run `45826171353`）。
   
   根因：`python -m tw_etf_pages news` 在抓新聞後會呼叫 `render_site`，而策略頁的 `build_*_view` 會改寫已追蹤檔，尤其是 `data/strategy/52week/trend.json` 與 `lottery/trend.json`（每次寫入新的 `updated_at`），也可能補寫 `data/changes`。workflow 卻只 `git add data/news site`，commit 後留下未暫存變更，`git pull --rebase` 因而失敗：`error: cannot pull with rebase: You have unstaged changes.` 六次失敗 log 都是同一句。這些策略檔是 11/26 晚到 11/27 上午陸續加入的，正好接在最後一次成功新聞 run 之後。
   
   修復：`news.yml` 改為 `git add data/news data/strategy data/changes site`，`git pull --rebase --autostash`，push 失敗最多再試 3 次。詳見 §3.2。注意：平日 17:00 新聞仍走 holdings workflow，那段期間 holdings 有成功 run，所以正式站新聞並未整段空白。

2. **`futures-hedge` 的 60／250 日 beta 仍在累積。** 序列從本站上線日起算。`data/strategy/futhedge/series.json` 目前列有 2026-11-26、2026-11-27（11/28 為週六非交易日）。2026-12-01 06:36 的 holdings run（`last_run.json`）時，`status.date` 仍為 2026-11-27，報酬序列只有 1 天，頁面上 60／250 日 beta 顯示「累積中」，試算器可自填 beta。

3. **投信首次買超是否加「≥100 張」過濾門檻，待使用者決定**（內部編號 EP-1）。程式裡 `sitc_first_buy.BIG_LOTS = 100` 的註解是「較有意義的買超」門檻，**僅用於統計顯示，名單不過濾**。在使用者拍板前不要改成過濾。

4. **庫藏股、內部人等策略資料也是從上線日累積**（約 2026-11-27 起）；滿規定窗期後才做比較判讀。頁面上會寫「資料累積中」。

5. **文件小過時（不必立刻改，改的話順便修正即可）：**
   - `config.yaml` 的 `fetch.user_agent` 仍寫 `https://github.com/qsweb3/tw-etf-pages`（repo 為 `solymx/tw-etf-pages`）。

---

## 10. 交接檢查清單

- [ ] 新帳號已連接 GitHub：同一 `solymx` 帳號，或已被加為 collaborator，且能 push、觸發 Actions、看 log、部署 Pages
- [ ] `gh auth status` 正常；`gh run list --repo solymx/tw-etf-pages`、`gh workflow run` 可用（scope 含 `repo`、`workflow`）
- [ ] 每次工作都重新 clone，不依賴舊的本機目錄
- [ ] 已讀本文件、`README.md`、`config.yaml`、`.github/workflows/update.yml`、`news.yml`
- [ ] 在新帳號重建 §5.A 平日 18:47 巡檢（用本文件的新 prompt，不要用 2026-11-26 舊版）
- [ ] 在新帳號重建 §5.B 平日 21:30 融資補更新
- [ ] 在新帳號重建 §5.C 週六 16:56 籌碼對照
- [ ] 已與使用者確認「台股投資策略研究」bot 的銜接方式（新帳號自建／授權，或由使用者轉交已 OK 的規格）
- [ ] 跑一次健康檢查：正式站 HTTP 200；多數主動 ETF「資料日」合理（交易日應為當日或上一交易日）；`data/last_run.json` 的 `errors` 為 `[]`
- [ ] 知道 push 之後還要手動 dispatch，以及 artifact 錯誤最多重試 3 次
- [ ] 知道未解：futures-hedge beta 累積中、投信首次買超 ≥100 張門檻待決（新聞 workflow 排程失敗已於 2026-12-01 修復，見 §9.1）
- [ ] 所有對外判斷都附「不構成投資建議」

---

## 附錄：常用參數位置

| 想改 | 位置 |
|---|---|
| 異動資料日下拉天數（使用者指定 10） | `render.CHANGE_HISTORY_MAX_DAYS` |
| 占位列門檻 | `config.yaml` → `placeholder` |
| 近 20 天趨勢天數 | `trend.build_holdings_trend` |
| 排程時間 | `update.yml`／`news.yml` 的 cron（寫 UTC；台灣 = UTC+8）；改完同步本文件 §3 與 README |
| 融資警示線 | `margin_ratio.CALL_LINE`（130） |
| 籌碼「明顯」門檻 | `chips.NOTABLE_PP`（0.5 個百分點） |
| KD 週期／超買賣線 | `taiex_kd.PERIOD`／`OVERSOLD`／`OVERBOUGHT` |
| 投信首次買超統計門檻 | `sitc_first_buy.BIG_LOTS`（目前不過濾名單；見 §9） |
