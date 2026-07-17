from __future__ import annotations

import re

# 標註前綴（主證:、次證:、‧ 主要:、(1)主要: 等）不是術語本體，比對前先剝除。
ITEM_PREFIX_PATTERN = re.compile(
    r"^[‧·•\-–—\d()（）.、\s]*(?:主證|次證|主要|次要|兼證|主|次)\s*[:：]\s*"
)

# 異體字/繁簡寫法變體統一；truth 與 pred 兩側套用同一轉換，只合併等價類，不影響其餘比對。
ITEM_CHAR_VARIANTS = str.maketrans(
    {"臺": "台", "痺": "痹", "証": "證", "症": "證", "溼": "濕", "喦": "癌", "岩": "癌"}
)

# 中英病名同義對照；key 為 normalize 後（去空白、小寫、變體轉換、去字尾）的名稱。
# ICD 標準名（icd-lookup 查核產物）與醫師手寫慣用名視為同義。
ITEM_SYNONYMS = {
    "allergicrhinitis": "過敏性鼻炎",
    "guillain-barresyndrome": "格林巴雷症候群",
    "guillain-barrésyndrome": "格林巴雷症候群",
    "guillain-barre'證候群": "格林巴雷症候群",
    "格林巴雷證候群": "格林巴雷症候群",
    "格林-巴利證候群": "格林巴雷症候群",
    "recurrentrtcerebellumtonsilglioma": "腦瘤",
    "腦部惡性腫瘤": "腦瘤",
    "腦惡性腫瘤": "腦瘤",
    "highgrade": "",
    "hemorrhoids": "痔瘡",
    "bell'spalsy": "顏面神經麻痺",
    "帕金森氏病": "帕金森氏",
    "巴金森氏": "帕金森氏",
    "巴金森氏病": "帕金森氏",
    "血管舒縮性及過敏性鼻炎": "過敏性鼻炎",
    "顫振": "震顫",
    "顫證": "震顫",
    "顫病": "震顫",
    "震掉": "震顫",
    "身振搖": "震顫",
    "風寒襲肺": "外感風寒",
    "風寒犯肺": "外感風寒",
    # 西醫病名寫法差異
    "便祕": "便秘",
    "胃食道逆流性疾病": "胃食道逆流",
    "gastroesophagealrefluxdisease": "胃食道逆流",
    "gerd": "胃食道逆流",
    "吞酸": "胃食道逆流",
    "噫酸": "胃食道逆流",
    "咽酸": "胃食道逆流",
    "bell氏麻痹": "顏面神經麻痺",
    "貝爾氏麻痹": "顏面神經麻痺",
    "pepticulcer": "胃潰瘍",
    "dyspepsia": "消化不良",
    "功能性消化不良": "消化不良",
    "嚴重特殊傳染性肺炎後的病況": "長新冠",
    "長新冠證候群": "長新冠",
    "長新冠後遺證": "長新冠",
    "新冠後遺證": "長新冠",
    "新冠肺炎後遺證（長新冠）": "長新冠",
    "慢性病毒性b型肝炎未伴有d型肝炎病毒": "b型肝炎",
    "乙型肝炎": "b型肝炎",
    "b型肝炎帶原": "b型肝炎",
    "停經及女性更年期之病況": "停經後症候群",
    "第四期慢性腎臟疾病(重度)": "第四期慢性腎臟病",
    # 中醫病名寫法差異
    "大便秘結": "便秘",
    "洩瀉": "泄瀉",
    "洩瀉病": "泄瀉",
    "胃脘痛": "胃痛",
    "胃脘疼痛": "胃痛",
    "癭病": "癭瘤",
    "口瘡": "口舌生創",
    "口舌生瘡": "口舌生創",
    "面癱": "口眼喎斜",
    "口眼歪斜": "口眼喎斜",
    "鼻過敏": "鼻鼽",
    "落髮": "脫髮",
    "油風": "斑禿",
    "目不瞑": "失眠",
    "不得眠": "失眠",
    "不得臥": "失眠",
    "不寐": "失眠",
    "無眠": "失眠",
    "不眠": "失眠",
    "少睡": "失眠",
    "少寐": "失眠",
    "不睡": "失眠",
}

# 證型/病名的贅字尾（「肝腎陰虛證」=「肝腎陰虛」）；只在剝除後仍有實質內容時剝除。
ITEM_SUFFIX_PATTERN = re.compile(r"(?:證|型)$")

# 一格塞多個術語時先拆開：頓號/逗號/分號一律切分；空白只在兩側都是中文字時切分，
# 避免拆壞 "Bell's palsy" 這類英文病名。
ITEM_SEPARATOR_PATTERN = re.compile(r"[、，,;；/]+|合併|併")
CJK_SPACE_PATTERN = re.compile(r"(?<=[一-鿿])\s+(?=[一-鿿])")
NUMBERED_LABEL_PATTERN = re.compile(r"\s+(?=[（(]\d+[)）])")
# External RAG often appends an English/ICD description in parentheses, e.g.
# 「過敏性鼻炎（Allergic rhinitis, unspecified）」.  The Chinese diagnosis is
# the comparable item; remove only parenthetical text containing ASCII letters.
ENGLISH_PARENTHETICAL_PATTERN = re.compile(
    r"[（(][^（）()]*[A-Za-z][^（）()]*[）)]"
)


def split_compound_items(value: str) -> list[str]:
    # Separators inside parenthetical English/ICD descriptions are part of the
    # same item, e.g. "過敏性鼻炎（Allergic rhinitis, unspecified）".
    parts: list[str] = []
    start = 0
    depth = 0
    index = 0
    while index < len(value):
        char = value[index]
        if char in "（(":
            depth += 1
            index += 1
            continue
        if char in "）)":
            depth = max(0, depth - 1)
            index += 1
            continue
        separator = None
        if depth == 0:
            for candidate in ("合併", "併"):
                if value.startswith(candidate, index):
                    separator = candidate
                    break
            if separator is None and char in "、，,;；/":
                separator = char
        if separator is not None:
            parts.append(value[start:index])
            index += len(separator)
            start = index
        else:
            index += 1
    parts.append(value[start:])

    pieces: list[str] = []
    for part in parts:
        for piece in NUMBERED_LABEL_PATTERN.split(part):
            pieces.extend(CJK_SPACE_PATTERN.split(piece))
    return pieces


def normalize_item(value: str) -> str:
    text = value.strip()
    while True:
        text, replacements = ENGLISH_PARENTHETICAL_PATTERN.subn("", text)
        if replacements == 0:
            break
    text = ITEM_PREFIX_PATTERN.sub("", text)
    text = re.sub(r"\s+", "", text).translate(ITEM_CHAR_VARIANTS).lower()
    if text not in ITEM_SYNONYMS:
        stripped = ITEM_SUFFIX_PATTERN.sub("", text)
        if len(stripped) >= 3:
            text = stripped
    result = ITEM_SYNONYMS.get(text, text)
    return result.translate(ITEM_CHAR_VARIANTS).lower()
