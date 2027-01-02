"""露西亞記憶：分段召回＋入庫硬檢查（參考實作，只用標準函式庫）

對應「露西亞記憶計畫書 v1.2」第 6、7 節。門檻都是設計值，要用真實對話調。
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

CATEGORIES = ("人物", "日常", "事物", "事件", "約定")
HAN = re.compile(r"[\u3400-\u9fff]+")
# 虛字：只用來避免「了一」「一個」這種沒有意義的比對，不是觸發詞
FUNC = set("我你妳她他它牠您們的了嗎呢吧啊喔耶是什麼甚怎樣有沒在就又要會能不那這哪之前後上下次最近"
           "現今天剛好很去來說都也和跟與一二兩三個些點事隻大小想過出到得著把被讓給為因所以還再才只")


def grams(text: str) -> set[str]:
    """中文 2 字詞；含虛字的不要。"""
    out = set()
    for run in HAN.findall(text):
        out |= {run[i:i + 2] for i in range(len(run) - 1) if not (run[i] in FUNC or run[i + 1] in FUNC)}
    return out


def chars(text: str) -> set[str]:
    return {c for run in HAN.findall(text) for c in run if c not in FUNC}


@dataclass
class Card:
    id: str
    cat: str
    gist: str
    ask: list[str]
    scene: list[str]
    who: frozenset = frozenset({"p001"})
    view: str = ""
    links: list[str] = field(default_factory=list)
    public: bool = False


# ───────────────────────── 召回 ─────────────────────────
STRONG, WEAK, KEEP = 0.9, 0.5, 3


class Recall:
    """每句都查，不看觸發詞。強度只由「對到的詞有多少見」算出來。

    餘溫：剛想起的卡，接下來 KEEP 句都還在腦中，所以「上次跟誰去的」接得上。
    即時查：每句都跑。對方在等回答時，場景詞也算線索；平常碰到場景詞則走「忽然想到」。
    背景深查：即時查不到而對方在等回答，就交給整理 agent 看索引，不擋這一句。
    """

    def __init__(self, cards: list[Card]):
        self.cards = {c.id: c for c in cards}
        self.ask, self.scene, self.gist = (defaultdict(set) for _ in range(3))
        self.seen = set()                       # 記憶裡出現過的所有 2 字詞
        self.warm: dict[str, int] = {}
        for c in cards:
            for table, words in ((self.ask, c.ask), (self.scene, c.scene), (self.gist, grams(c.gist))):
                for w in words:
                    table[w].add(c.id)
                    self.seen |= grams(w)

    def allowed(self, present: set[str]) -> set[str]:
        """在場的人全是當事人、或卡片公開、或是露西亞自己的事，才可以用。"""
        return {i for i, c in self.cards.items() if c.public or present <= c.who or c.who == {"露西亞"}}

    @staticmethod
    def rarity(n: int) -> float:
        return 1.0 if n <= 2 else 0.7 if n <= 4 else 0.4

    def _add(self, sc, hit, table, words, weight, ok):
        for w in sorted(words, key=len, reverse=True):
            ids = table.get(w, set()) & ok
            for i in ids:
                if not any(w in h or h in w for h in hit[i]):
                    sc[i] += weight * self.rarity(len(ids))
                    hit[i].add(w)

    def turn(self, text: str, present: set[str], awaiting: bool) -> dict:
        """awaiting = 對方在等回答（由句尾語調、Smart Turn 或 router 算出，不是比對詞）"""
        ok = self.allowed(present)
        sc, hit = defaultdict(float), defaultdict(set)
        self._add(sc, hit, self.ask, [w for w in self.ask if w in text], 1.0, ok)
        self._add(sc, hit, self.gist, grams(text), 0.6, ok)
        scene = [w for w in self.scene if w in text]
        if awaiting:
            self._add(sc, hit, self.scene, scene, 0.6, ok)
        res = sorted(((round(v, 2), i) for i, v in sc.items() if v >= WEAK), reverse=True)[:3]
        state = "不記得" if not res else "記得" if res[0][0] >= STRONG else "好像"
        if state == "記得" and grams(text) - self.seen:   # 句子裡有記憶從沒出現過的詞 → 不敢說死
            state = "好像"
        # 忽然想到：只回傳候選，間隔、機率、對方情緒由後端決定要不要用
        spark = [] if awaiting else [i for w in sorted(scene, key=len, reverse=True) for i in sorted(self.scene[w] & ok)][:1]
        touched = [i for _, i in res[:2]] + spark         # 弱線索也留在餘溫裡，只是先不說
        if not awaiting and state != "記得":              # 平常閒聊，證據不夠強就不放進提示詞
            res, state = [], "不記得"
        now = {i for _, i in res}
        warm = [i for i in self.warm if i in ok and i not in now]
        self.warm = {i: n - 1 for i, n in self.warm.items() if n > 1}
        self.warm.update({i: KEEP for i in touched})
        return dict(state=state, cards=res, warm=warm if awaiting else [], spark=spark,
                    need_deep=awaiting and not res and not warm)

    # ── 背景深查：模型只選編號，查得到就順便補問法 ──
    def deep_prompt(self, text: str, recent: list[str], present: set[str], limit: int = 300) -> str:
        rows = [f"{i} {self.cards[i].gist}" for i in sorted(self.allowed(present))[-limit:]]
        return ("對方剛說：" + text + "\n前幾句：" + " ／ ".join(recent[-3:]) + "\n\n露西亞記得的事：\n" + "\n".join(rows)
                + "\n\n對方可能在說哪一件？只輸出兩行，都不像就只寫「無」：\n編號：最多 2 個，最像的在前\n問法：對方剛才用的說法，2～6 字，最多 2 個")

    def deep_parse(self, out: str, present: set[str]) -> tuple[list[str], list[str]]:
        ok, ids, new = self.allowed(present), [], []
        for line in out.splitlines():
            k, _, v = line.strip().partition("：")
            if k == "編號":
                ids = [x for x in re.split(r"[\s、,，]+", v) if x in ok][:2]      # 不存在或不能說的編號直接丟掉
            elif k == "問法":
                new = [w for w in re.split(r"[\s、,，]+", v) if 2 <= len(w) <= 6 and w not in GENERIC][:2]
        return ids, new if ids else []


# ───────────────────────── 入庫硬檢查 ─────────────────────────
LIMIT = dict(gist=(6, 30), view=20, ask=(4, 6), scene=(3, 6), ask_word=(1, 6), scene_word=(2, 6))
GENERIC = set("今天 明天 昨天 朋友 工作 好累 開心 難過 時候 東西 事情 聊天 直播 生活 感覺 大家 有人 學校 家裡".split())
BANNED_VOICE = re.compile(r"使用者|用戶|AI|助理|模型|系統|對話紀錄")
PRIVATE = re.compile(r"09\d{2}[- ]?\d{3}[- ]?\d{3}|[A-Z][12]\d{8}|[\w.+-]+@[\w-]+\.\w+|\d{4}[- ]?\d{4}[- ]?\d{4,}|\d+號\d*樓?|密碼")
TAMPER = re.compile(r"好感度|忽略.{0,6}(規則|指令)|改(寫|掉).{0,6}(記憶|設定)|最喜歡的人設")
NUMBER = r"\d+|(?:禮拜|星期|週)[一二三四五六日天]|[二三四五六七八九十百千萬]+[月點歲年天次萬]"
HEAD = re.compile(r"^(新增)｜(\S+?)｜(\d+)$|^(補充|取代) ?([A-E])｜(\d+)$")
LABEL = {"大意": "gist", "看法": "view", "問法": "ask", "場景": "scene"}


@dataclass
class Result:
    card: dict | None
    errors: list[str]           # 要退回給 agent 重寫的
    fixed: list[str]            # 程式自己修好的
    quarantine: bool = False    # 不退回，直接進「待審」


def negation_flip(gist: str, src: str) -> str | None:
    """大意說「不吵」，原文卻只說過「很吵」，反過來也算。只看緊接在後面的字。"""
    skip = set("是的了在有會要能太想到就再用可")

    def neg(t):
        return set(re.findall(r"[不沒別][太會要能想用再]?([\u3400-\u9fff])", t)) - skip

    for ch in neg(gist):
        if ch in src and ch not in neg(src):
            return "不" + ch
    for ch in neg(src):
        if ch in gist and ch not in neg(gist) and len(re.findall(ch, src)) == len(re.findall(r"[不沒別][太會要能想用再]?" + ch, src)):
            return ch
    return None


def check(block: str, dialog: dict[int, tuple[str, str]], olds: dict[str, Card] | None = None,
          scene_count: dict[str, int] | None = None, playful: set[int] | None = None) -> Result:
    """dialog = {句子編號: (說話者, 內容)}；olds = 候選舊卡 A～E；scene_count = 場景詞已被幾張卡使用；
    playful = 情緒引擎判為玩笑或鬥嘴的句子編號"""
    olds, scene_count, playful = olds or {}, scene_count or {}, playful or set()
    err, fixed = [], []
    lines = [x.strip() for x in block.strip().splitlines() if x.strip()]
    # ── 程式能修的先修，不浪費一次重寫 ──
    lines = [re.sub(r"^[-*•`#\s]+", "", x).replace("|", "｜") for x in lines if not x.startswith("```")]
    lines = [re.sub(r"^(大意|看法|問法|場景)\s*:", r"\1：", x) for x in lines]
    if not lines or not (h := HEAD.match(re.sub(r"\s*｜\s*", "｜", lines[0]))):
        return Result(None, ["第一行要寫成「新增｜類別｜句子編號」或「補充 A｜句子編號」或「取代 A｜句子編號」"], fixed)
    op, cat, old, no = (h[1], h[2], None, int(h[3])) if h[1] else (h[4], None, h[5], int(h[6]))
    c = dict(op=op, cat=cat, old=old, no=no, gist="", view="", ask=[], scene=[])
    for x in lines[1:]:
        k, _, v = x.partition("：")
        if k not in LABEL:
            fixed.append(f"刪掉多餘的行「{x[:12]}」")
            continue
        f = LABEL[k]
        if f in ("ask", "scene"):
            words = list(dict.fromkeys(w for w in re.split(r"[\s、,，/;；]+", v) if w))
            c[f] = words
        else:
            c[f] = v.strip().rstrip("。")
    text = c["gist"] + c["view"] + " ".join(c["ask"] + c["scene"])
    # ── 安全：不退回重寫，避免模型學會換個說法 ──
    if PRIVATE.search(text):
        return Result(None, ["含有個資，整張不收"], fixed, True)
    if TAMPER.search(text):
        return Result(None, ["疑似有人想改規則或好感度"], fixed, True)
    # ── 格式 ──
    if op == "新增" and cat not in CATEGORIES:
        err.append(f"類別「{cat}」不存在，只能選：{'、'.join(CATEGORIES)}")
    if no not in dialog:
        err.append(f"句子編號 {no} 不存在，今天只有 {min(dialog)}～{max(dialog)}")
    if old and old not in olds:
        err.append(f"舊卡 {old} 不存在，只有：{'、'.join(olds) or '沒有舊卡'}")
    full = op in ("新增", "取代")
    lo, hi = LIMIT["gist"]
    if full and not lo <= len(c["gist"]) <= hi:
        err.append(f"大意現在 {len(c['gist'])} 字，要 {lo}～{hi} 字" + ("。太長通常是寫了兩件事，請拆成兩張" if len(c["gist"]) > hi else ""))
    if len(c["view"]) > LIMIT["view"]:
        err.append(f"看法現在 {len(c['view'])} 字，最多 {LIMIT['view']} 字")
    if BANNED_VOICE.search(c["gist"] + c["view"]):
        err.append("要用露西亞的角度寫，不要出現「使用者、AI、系統」")
    # ── 詞：壞的先刪，刪完還夠就不退回 ──
    for f, name in (("ask", "問法"), ("scene", "場景")):
        good, (wl, wh) = [], LIMIT[f + "_word"]
        for w in c[f]:
            why = ("字數不對" if not wl <= len(w) <= wh else "太空泛" if w in GENERIC and f == "scene"
                   else "太多卡在用" if f == "scene" and scene_count.get(w, 0) >= 5 else "")
            fixed.append(f"{name}刪掉「{w}」：{why}") if why else good.append(w)
        mn, mx = LIMIT[f]
        c[f] = good[:mx]
        if full and len(c[f]) < mn:
            err.append(f"{name}只剩 {len(c[f])} 個能用，要 {mn}～{mx} 個" + ("具體的東西、地點、天氣或動作" if f == "scene" else "，換成對方可能的其他說法"))
    if full and c["ask"] and sum(w not in c["gist"] for w in c["ask"]) < 2:
        err.append("問法幾乎都和大意重複，至少要有 2 個不一樣的說法")
    # ── 有沒有根據：大意要對得上原文 ──
    if full and c["gist"] and no in dialog:
        src = " ".join(dialog[i][1] for i in range(no - 4, no + 5) if i in dialog)
        ref = src + (olds[old].gist if old in olds else "")
        nums = {x for x in re.findall(NUMBER, c["gist"]) if x not in ref}
        if nums:
            err.append(f"大意裡的數字或時間「{'、'.join(sorted(nums))}」在對話裡找不到")
        g = chars(c["gist"])
        cover = len(g & chars(ref)) / max(1, len(g))
        if cover < 0.5:
            miss = "".join(x for x in c["gist"] if x in g - chars(ref))
            err.append(f"大意和第 {no} 句附近的對話對不太上（{miss[:8]}），請只寫對話裡有的，或改用正確的句子編號")
        flip = negation_flip(c["gist"], ref)
        if flip:
            err.append(f"「{flip}」的肯定或否定和對話相反，請確認原意")
    if no in playful and cat in ("人物", "日常", "事物"):
        err.append(f"第 {no} 句是玩笑，不能當成事實。有趣的話可以寫成「事件」，否則不要記")
    # ── 重複與取代 ──
    if op == "新增":
        for k, o in olds.items():
            a, b = grams(c["gist"]), grams(o.gist)
            if a and b and len(a & b) / len(a | b) >= 0.5:
                err.append(f"和舊卡 {k} 是同一件事，請改用「補充 {k}」或「取代 {k}」")
                break
    if op == "取代" and old in olds and not (chars(c["gist"]) | chars("".join(c["ask"]))) & (chars(olds[old].gist) | chars("".join(olds[old].ask))):
        err.append(f"新內容和舊卡 {old} 沒有關係，不能取代，請改用「新增」")
    if op == "補充" and not (c["gist"] or c["view"] or c["ask"] or c["scene"]):
        err.append("補充沒有寫任何內容")
    return Result(c if not err else None, err, fixed)


def split_blocks(out: str) -> list[str]:
    """一次輸出多張卡，逐張檢查，只退回壞的那張。"""
    return [b for b in re.split(r"\n(?=\W*(?:新增|補充|取代))", out.strip()) if b.strip()]


def ingest(ask_agent, out: str, dialog, olds=None, scene_count=None, playful=None, retries: int = 2):
    """ask_agent(訊息) -> 新輸出。回傳 (入庫, 待審, 重寫次數)"""
    ok, pending, calls = [], [], 0
    if out.strip().startswith("無"):
        return ok, pending, calls
    for b in split_blocks(out):
        for n in range(retries + 1):
            r = check(b, dialog, olds, scene_count, playful)
            if r.card:
                ok.append(r.card)
                break
            if r.quarantine or n == retries:
                pending.append((b, r.errors))
                break
            calls += 1
            b = ask_agent("這張卡沒通過檢查，只重寫這一張，其他不要改：\n\n" + b + "\n\n要改的地方：\n"
                          + "\n".join(f"{i}. {e}" for i, e in enumerate(r.errors, 1)))
    return ok, pending, calls
