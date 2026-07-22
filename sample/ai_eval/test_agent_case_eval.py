"""病例評估主測試(全量執行 + 續跑 + error retry)與評分器單元測試。

直接執行(預設今天的報告路徑,--reasoning-efforts 控制批次):
    pytest training/tests/ai_eval/test_agent_case_eval.py -s
續跑今天同名報表尚未完成的病例:
    pytest training/tests/ai_eval/test_agent_case_eval.py --continue --reasoning-efforts medium -s
指定報告(effort 從檔名推斷):
    pytest training/tests/ai_eval/test_agent_case_eval.py --retry-report training/reports/2026-07-10-中醫內科-medium.xlsx -s
"""

from __future__ import annotations

import asyncio
import shutil
import json
import logging
import os
import re
import signal
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import BadZipFile

import pytest

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
AI_EVAL_DIR = Path(__file__).resolve().parent
if str(AI_EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(AI_EVAL_DIR))
from eval_item_normalization import normalize_item, split_compound_items  # noqa: E402
from web.config import get_settings  # noqa: E402


pytestmark = pytest.mark.ai_eval

TESTING_DATA_DIR = REPO_ROOT / "data" / "testing" / "outputs"
RESULTS_DIR = REPO_ROOT / "training" / "reports"
EVAL_LOG_PATH = REPO_ROOT / "logs" / "pytest_eval.log"
COPILOT_RUNTIME_LOG_PATH = REPO_ROOT / "logs" / "patient_wiki_copilot_cli.log"
COPILOT_CLI_PATH = REPO_ROOT / "web" / "tools" / "patient_wiki_copilot.py"
EVAL_TIMEOUT_SECONDS = 900
EVAL_RUN_DATE = datetime.now().astimezone().date().isoformat()
SETTINGS = get_settings()
RAG_API_URL = SETTINGS.rag_api_url.strip()
RAG_API_KEY = SETTINGS.rag_api_key.strip()

PROFILE_INSTRUCTIONS = {
    "rules_only": "",
    "clinical": "",
    "clinical_skills": "",
    "external_rag": "",
}

OUTPUT_KEYS = ("diagnosis", "treatment", "analysis")
EVAL_PROFILES = tuple(PROFILE_INSTRUCTIONS)
# Runtime evaluation currently covers only the full workflow profile.
ACTIVE_EVAL_PROFILES = ("clinical_skills",)
EVAL_REASONING_EFFORTS = ("medium", "high")
EVAL_PROFILE_RETRIES = 1
EVAL_TASK = "query"

DIAGNOSIS_FIELDS = ("西醫病名", "中醫病名", "證型", "治則")
PHYSICIAN_REVIEW_SHEET = "醫師評估分析"
PHYSICIAN_REVIEW_COLUMN_WIDTHS = {
    "profile": 14,
    "case_id": 18,
    "科別": 12,
    "性別年齡": 12,
    "就診日": 12,
    "主訴": 36,
    "現病史": 56,
    "過去病史": 46,
    "四診": 56,
    "AI 產生的分析討論": 64,
    "AI 產生的診斷": 36,
    "AI 產生的處方用藥": 56,
    "LLM-as-a-Judge": 36,
    "醫師評估": 36,
    "醫師評語": 36,
}


def write_xlsx_report(
    output_path: Path,
    sheets: dict[str, list[dict[str, Any]]],
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    workbook.remove(workbook.active)
    for sheet_name, rows in sheets.items():
        worksheet = workbook.create_sheet(sheet_name[:31])
        headers = (
            list(dict.fromkeys(key for row in rows for key in row)) if rows else []
        )
        worksheet.append(headers)
        for row in rows:
            worksheet.append([row.get(header, "") for header in headers])
        apply_worksheet_formatting(worksheet, headers, rows, sheet_name)

    workbook.save(output_path)


EMPTY_TASK_METRICS = {
    "precision": "",
    "recall": "",
    "f1": "",
    "western_diagnosis_f1": "",
    "western_diagnosis_tp": "",
    "western_diagnosis_fp": "",
    "western_diagnosis_fn": "",
    "western_diagnosis_precision": "",
    "western_diagnosis_recall": "",
    "chinese_diagnosis_f1": "",
    "chinese_diagnosis_tp": "",
    "chinese_diagnosis_fp": "",
    "chinese_diagnosis_fn": "",
    "chinese_diagnosis_precision": "",
    "chinese_diagnosis_recall": "",
    "syndrome_macro_f1": "",
    "syndrome_micro_f1": "",
    "syndrome_tp": "",
    "syndrome_fp": "",
    "syndrome_fn": "",
    "syndrome_precision": "",
    "syndrome_recall": "",
    "diagnosis_overall_f1": "",
    "formula_top1_accuracy": "",
    "formula_top3_accuracy": "",
    "herb_f1": "",
    "herb_tp": "",
    "herb_fp": "",
    "herb_fn": "",
    "herb_precision": "",
    "herb_recall": "",
    "prescription_jaccard": "",
    "prescription_intersection": "",
    "prescription_union": "",
    "physician_medication_f1": "",
    "acupoint_f1": "",
    "physician_rubric_score": "",
    "safety_violation_rate": "",
}

LOGGER = logging.getLogger(__name__)
LOG_PREVIEW_LIMIT = 6000


CASE_CONTEXT_TEMPLATE = """陌生病例 query，沒有 patient ID，請分析以下病例並且依照格式回覆。

病例資料：
{case_payload_json}
"""


@dataclass(slots=True)
class EvalCase:
    case_id: str
    source_stem: str
    department: str
    case_payload: dict[str, Any]
    truth_json: dict[str, Any]


@dataclass(slots=True)
class EvalRecord:
    reasoning_effort: str
    profile: str
    case_id: str
    task: str
    truth_json: dict[str, Any]
    pred_json: dict[str, Any] | None
    output_text: str
    raw_response: str
    error_type: str


class InvalidReportError(ValueError):
    pass


def configure_eval_file_logging() -> None:
    EVAL_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    LOGGER.setLevel(logging.INFO)

    for handler in root_logger.handlers:
        if (
            isinstance(handler, logging.FileHandler)
            and Path(handler.baseFilename) == EVAL_LOG_PATH
        ):
            LOGGER.info("pytest_eval_log_path=%s", EVAL_LOG_PATH)
            LOGGER.info("copilot_runtime_log_path=%s", COPILOT_RUNTIME_LOG_PATH)
            print(f"eval_log_path={EVAL_LOG_PATH}")
            print(f"copilot_runtime_log_path={COPILOT_RUNTIME_LOG_PATH}")
            return

    file_handler = logging.FileHandler(EVAL_LOG_PATH, mode="a", encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    root_logger.addHandler(file_handler)
    LOGGER.info("pytest_eval_log_path=%s", EVAL_LOG_PATH)
    LOGGER.info("copilot_runtime_log_path=%s", COPILOT_RUNTIME_LOG_PATH)
    print(f"eval_log_path={EVAL_LOG_PATH}")
    print(f"copilot_runtime_log_path={COPILOT_RUNTIME_LOG_PATH}")


def log_text(label: str, text: str, *, limit: int = LOG_PREVIEW_LIMIT) -> None:
    normalized = str(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(normalized) > limit:
        normalized = (
            normalized[:limit] + f"\n... <truncated {len(str(text)) - limit} chars>"
        )
    LOGGER.info("%s:\n%s", label, normalized)


def log_json(label: str, value: Any, *, limit: int = LOG_PREVIEW_LIMIT) -> None:
    log_text(label, json.dumps(value, ensure_ascii=False, indent=2), limit=limit)


def text_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "、".join(text_value(item) for item in value if text_value(item))
    return str(value).strip()


def labeled_multiline_text(value: dict[str, str]) -> str:
    return "\n".join(
        f"{label}：{text.strip()}"
        for label, text in value.items()
        if isinstance(text, str) and text.strip()
    )


def require_string_list(value: Any, path: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{path} must be list[str]")
    return value


def require_object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be object")
    return value


def require_keys(value: dict[str, Any], keys: set[str], path: str) -> None:
    if set(value) != keys:
        expected = ", ".join(sorted(keys))
        raise ValueError(f"{path} keys must be {expected}")


def require_string(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{path} must be str")
    return value


def normalize_case_output(value: Any, path: str) -> dict[str, Any]:
    """只接受新版標準輸出。

    新版標準輸出的最外層必須直接是：
    {"診斷": ..., "處方用藥": ..., "分析討論": ...}
    """
    output = require_object(value, path)
    validate_case_output_schema(output)
    return output


def validate_case_output_schema(output: dict[str, Any]) -> None:
    require_keys(output, {"診斷", "處方用藥", "分析討論"}, "top-level")
    validate_diagnosis_schema(output["診斷"])
    validate_treatment_schema(output["處方用藥"])
    validate_analysis_schema(output["分析討論"])


def validate_diagnosis_schema(value: Any) -> None:
    diagnosis = require_object(value, "診斷")
    require_keys(diagnosis, set(DIAGNOSIS_FIELDS), "診斷")
    for field in DIAGNOSIS_FIELDS:
        require_string_list(diagnosis[field], f"診斷.{field}")


def validate_treatment_schema(value: Any) -> None:
    treatment = require_object(value, "處方用藥")
    require_keys(treatment, {"針灸", "內服藥"}, "處方用藥")
    validate_acupuncture_schema(treatment["針灸"])
    validate_medicine_schema(treatment["內服藥"])


def validate_acupuncture_schema(value: Any) -> None:
    path = "處方用藥.針灸"
    acupuncture = require_object(value, path)
    require_keys(acupuncture, {"穴位", "原文"}, path)
    require_string_list(acupuncture["穴位"], f"{path}.穴位")
    require_string(acupuncture["原文"], f"{path}.原文")


def validate_medicine_schema(value: Any) -> None:
    path = "處方用藥.內服藥"
    medicine = require_object(value, path)
    require_keys(medicine, {"方劑", "藥材", "頻次"}, path)
    require_string_list(medicine["方劑"], f"{path}.方劑")
    require_string_list(medicine["頻次"], f"{path}.頻次")
    if not isinstance(medicine["藥材"], list):
        raise ValueError(f"{path}.藥材 must be list")
    for index, herb in enumerate(medicine["藥材"]):
        herb_path = f"{path}.藥材[{index}]"
        herb_object = require_object(herb, herb_path)
        require_keys(herb_object, {"名稱", "克數"}, herb_path)
        require_string(herb_object["名稱"], f"{herb_path}.名稱")
        require_string(herb_object["克數"], f"{herb_path}.克數")


def validate_analysis_schema(value: Any) -> None:
    analysis = require_object(value, "分析討論")
    require_keys(analysis, {"病因", "病位", "解剖位置", "病性", "病勢"}, "分析討論")
    for field in ("病因", "病位", "解剖位置", "病勢"):
        require_string(analysis[field], f"分析討論.{field}")
    nature = require_object(analysis["病性"], "分析討論.病性")
    require_keys(nature, {"主證", "次證"}, "分析討論.病性")
    require_string(nature["主證"], "分析討論.病性.主證")
    require_string(nature["次證"], "分析討論.病性.次證")


def strip_json_code_fence(response_text: str) -> str:
    stripped = response_text.strip()
    fenced = re.search(
        r"```(?:json)?\s*(.*?)\s*```",
        stripped,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if fenced:
        return fenced.group(1).strip().strip("`").strip()
    return stripped.strip("`").strip()


def extract_json_candidate(response_text: str) -> str:
    """盡量取出 LLM 回覆中的 JSON 物件。

    支援：
    1. ```json ... ``` markdown code fence
    2. 前後夾雜說明文字，但中間有完整 {...}
    3. 少數模型漏掉最外層大括號，只輸出 "診斷": ..., "處方用藥": ..., "分析討論": ...
    """
    text = strip_json_code_fence(response_text)
    if not text:
        return ""

    if '"診斷"' in text and '"處方用藥"' in text and '"分析討論"' in text:
        stripped = text.strip().strip(",")
        if stripped.startswith('"診斷"'):
            return "{" + stripped + "}"

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        return text[first_brace : last_brace + 1].strip()

    if '"診斷"' in text and '"處方用藥"' in text and '"分析討論"' in text:
        return "{" + text.strip().strip(",") + "}"

    return text


def parse_model_output(response_text: str) -> tuple[dict[str, Any] | None, str]:
    candidate = extract_json_candidate(response_text)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        return (
            None,
            f"json_parse_error: {exc.msg} at line {exc.lineno} column {exc.colno}",
        )

    try:
        parsed = normalize_case_output(parsed, "model_output")
    except ValueError as exc:
        return None, f"json_schema_error: {exc}"

    return parsed, "normal"


def empty_case_output() -> dict[str, Any]:
    return {
        "診斷": {field: [] for field in DIAGNOSIS_FIELDS},
        "處方用藥": {
            "針灸": {"穴位": [], "原文": ""},
            "內服藥": {"方劑": [], "藥材": [], "頻次": []},
        },
        "分析討論": {
            "病因": "",
            "病位": "",
            "解剖位置": "",
            "病性": {"主證": "", "次證": ""},
            "病勢": "",
        },
    }


def list_of_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        values: list[str] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                values.append(item.strip())
            elif isinstance(item, dict):
                text = text_value(
                    item.get("名稱")
                    or item.get("name")
                    or item.get("text")
                    or item.get("value")
                )
                if text:
                    values.append(text)
        return values
    return []


def strings_from_value(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        strings: list[str] = []
        for item in value:
            strings.extend(strings_from_value(item))
        return strings
    if isinstance(value, dict):
        strings = []
        for key in ("name", "名稱", "text", "value", "diagnosis", "診斷"):
            if key in value:
                strings.extend(strings_from_value(value[key]))
        return strings
    return []


def normalize_rag_herbs(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    herbs: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, str):
            name = item.strip()
            dose = ""
        elif isinstance(item, dict):
            name = text_value(item.get("名稱") or item.get("name"))
            dose = text_value(item.get("克數") or item.get("dose") or item.get("dosage"))
        else:
            continue
        if name:
            herbs.append({"名稱": name, "克數": dose})
    return herbs


def normalize_rag_treatment_section(value: Any) -> dict[str, Any]:
    section = value if isinstance(value, dict) else {}
    acupuncture = section.get("針灸") if isinstance(section.get("針灸"), dict) else {}
    medicine = section.get("內服藥") if isinstance(section.get("內服藥"), dict) else {}
    return {
        "針灸": {
            "穴位": list_of_strings(acupuncture.get("穴位")),
            "原文": text_value(acupuncture.get("原文")),
        },
        "內服藥": {
            "方劑": list_of_strings(medicine.get("方劑")),
            "藥材": normalize_rag_herbs(medicine.get("藥材")),
            "頻次": list_of_strings(medicine.get("頻次")),
        },
    }


def normalize_rag_case_output(response_json: dict[str, Any]) -> dict[str, Any]:
    output = empty_case_output()

    diagnosis = response_json.get("診斷")
    if isinstance(diagnosis, dict):
        output["診斷"] = {
            field: list_of_strings(diagnosis.get(field)) for field in DIAGNOSIS_FIELDS
        }

    treatment = response_json.get("處方用藥")
    if isinstance(treatment, dict):
        output["處方用藥"] = normalize_rag_treatment_section(treatment)

    analysis = response_json.get("分析討論")
    if isinstance(analysis, dict):
        nature = analysis.get("病性") if isinstance(analysis.get("病性"), dict) else {}
        output["分析討論"] = {
            "病因": text_value(analysis.get("病因")),
            "病位": text_value(analysis.get("病位")),
            "解剖位置": text_value(analysis.get("解剖位置")),
            "病性": {
                "主證": text_value(nature.get("主證")),
                "次證": text_value(nature.get("次證")),
            },
            "病勢": text_value(analysis.get("病勢")),
        }

    validate_case_output_schema(output)
    return output


def normalize_rag_response(response_text: str) -> dict[str, Any]:
    parsed, _status = parse_model_output(response_text)
    if parsed is not None:
        return parsed

    try:
        response_json = json.loads(response_text)
    except json.JSONDecodeError:
        response_json = {"diagnosis": response_text}

    if isinstance(response_json, dict) and {
        "診斷",
        "處方用藥",
        "分析討論",
    }.issubset(response_json):
        return normalize_rag_case_output(response_json)

    output = empty_case_output()
    diagnosis = output["診斷"]
    if isinstance(response_json, dict):
        diagnosis["西醫病名"] = strings_from_value(
            response_json.get("西醫病名")
            or response_json.get("western_diagnosis")
            or response_json.get("western")
        )
        diagnosis["中醫病名"] = strings_from_value(
            response_json.get("中醫病名")
            or response_json.get("tcm_diagnosis")
            or response_json.get("chinese_diagnosis")
            or response_json.get("disease")
        )
        diagnosis["證型"] = strings_from_value(
            response_json.get("證型")
            or response_json.get("syndrome")
            or response_json.get("pattern")
        )
        diagnosis["治則"] = strings_from_value(
            response_json.get("治則")
            or response_json.get("treatment_principle")
            or response_json.get("treatment")
        )
        if not any(diagnosis.values()):
            diagnosis["中醫病名"] = strings_from_value(response_json)
    else:
        diagnosis["中醫病名"] = strings_from_value(response_json)

    if not any(diagnosis.values()):
        diagnosis["中醫病名"] = [response_text.strip()] if response_text.strip() else []

    return output


def classify_error_type(output_text: str) -> str:
    stripped = output_text.strip()
    if not stripped:
        return "blank"
    if stripped.startswith("ERROR:"):
        lowered = stripped.lower()
        if "json_parse_error" in lowered:
            return "json_parse_error"
        if "json_schema_error" in lowered:
            return "json_schema_error"
        if "connection error" in lowered:
            return "connection_error"
        if "timeout" in lowered:
            return "timeout"
        return "runtime_error"
    return "normal"


def build_case_context(case: EvalCase, profile: str) -> str:
    return CASE_CONTEXT_TEMPLATE.format(
        case_payload_json=json.dumps(
            {"病例資料": case.case_payload}, ensure_ascii=False, indent=2
        ),
    )


def flatten_case_output(output: dict[str, Any]) -> dict[str, str]:
    diagnosis = output["診斷"]
    analysis = output["分析討論"]
    nature = analysis["病性"]

    diagnosis_text = "\n".join(
        f"{field}：{text_value(diagnosis[field])}" for field in DIAGNOSIS_FIELDS
    )

    treatment = output["處方用藥"]
    acupuncture = treatment["針灸"]
    medicine = treatment["內服藥"]
    herb_text = "、".join(
        f"{item['名稱']} {item['克數']}".strip()
        for item in medicine["藥材"]
        if item["名稱"].strip()
    )
    treatment_lines: list[str] = []
    if acupuncture["穴位"]:
        treatment_lines.append(f"穴位：{text_value(acupuncture['穴位'])}")
    if acupuncture["原文"].strip():
        treatment_lines.append(f"針灸原文：{acupuncture['原文'].strip()}")
    if medicine["方劑"]:
        treatment_lines.append(f"方劑：{text_value(medicine['方劑'])}")
    if herb_text:
        treatment_lines.append(f"藥材：{herb_text}")
    if medicine["頻次"]:
        treatment_lines.append(f"頻次：{text_value(medicine['頻次'])}")

    analysis_text = "\n".join(
        (
            f"病因：{analysis['病因']}",
            f"病位：{analysis['病位']}",
            f"解剖位置：{analysis['解剖位置']}",
            f"主證：{nature['主證']}",
            f"次證：{nature['次證']}",
            f"病勢：{analysis['病勢']}",
        )
    )

    return {
        "diagnosis": diagnosis_text,
        "treatment": "\n".join(treatment_lines),
        "analysis": analysis_text,
    }


def item_set(values: list[str]) -> set[str]:
    result: set[str] = set()
    for value in values:
        for piece in split_compound_items(value):
            normalized = normalize_item(piece)
            if normalized:
                result.add(normalized)
    return result


def herb_set(output: dict[str, Any]) -> set[str]:
    herbs = output["處方用藥"]["內服藥"]["藥材"]
    return {
        normalize_item(item["名稱"])
        for item in herbs
        if normalize_item(item["名稱"])
    }


def formula_set(output: dict[str, Any]) -> set[str]:
    return item_set(output["處方用藥"]["內服藥"]["方劑"])


def formula_list(output: dict[str, Any]) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    for item in output["處方用藥"]["內服藥"]["方劑"]:
        normalized = normalize_item(item)
        if normalized and normalized not in seen:
            values.append(normalized)
            seen.add(normalized)
    return values


def medication_set(output: dict[str, Any]) -> set[str]:
    """處方用藥主分數使用：方劑 + 藥材名稱。

    劑量不放進 F1，劑量另外用 NMSE 評估。
    """
    return herb_set(output) | formula_set(output)


def acupoint_set(output: dict[str, Any]) -> set[str]:
    return item_set(output["處方用藥"]["針灸"]["穴位"])


def diagnosis_set(output: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    for field in DIAGNOSIS_FIELDS:
        values.update(item_set(output["診斷"][field]))
    return values


def diagnosis_field_set(output: dict[str, Any], field: str) -> set[str]:
    return item_set(output["診斷"][field])


def dosage_map(output: dict[str, Any]) -> dict[str, float]:
    values: dict[str, float] = {}
    for item in output["處方用藥"]["內服藥"]["藥材"]:
        herb_name = normalize_item(item["名稱"])
        if not herb_name:
            continue
        match = re.search(r"\d+(?:\.\d+)?", item["克數"])
        if match:
            values[herb_name] = float(match.group(0))
    return values


def score_prf(truth: set[str], pred: set[str]) -> dict[str, float | int]:
    tp = len(truth & pred)
    fp = len(pred - truth)
    fn = len(truth - pred)

    return {"tp": tp, "fp": fp, "fn": fn, **prf_from_counts(tp, fp, fn)}


def prf_from_counts(tp: int, fp: int, fn: int) -> dict[str, float]:
    """Calculate P/R/F1 once so pair and micro scores share edge semantics."""

    precision = tp / (tp + fp) if tp + fp else (1.0 if fn == 0 else 0.0)
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def score_field_micro(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]], field: str
) -> dict[str, float]:
    totals = {"tp": 0, "fp": 0, "fn": 0}
    for truth, pred in pairs:
        truth_set = diagnosis_field_set(truth, field)
        if not truth_set:
            # truth 未標註該欄位時不計分，避免空 truth 把整題判 0。
            continue
        scored = score_prf(truth_set, diagnosis_field_set(pred, field))
        totals["tp"] += int(scored["tp"])
        totals["fp"] += int(scored["fp"])
        totals["fn"] += int(scored["fn"])

    return prf_from_counts(totals["tp"], totals["fp"], totals["fn"])


def formula_top_k_accuracy(
    truth: dict[str, Any], pred: dict[str, Any], k: int
) -> float:
    truth_formulas = set(formula_list(truth))
    pred_formulas = set(formula_list(pred)[:k])
    if not truth_formulas:
        return 1.0 if not pred_formulas else 0.0
    return 1.0 if truth_formulas & pred_formulas else 0.0


def jaccard_similarity(truth: set[str], pred: set[str]) -> float:
    union = truth | pred
    if not union:
        return 1.0
    return len(truth & pred) / len(union)


def score_medication_prediction_pair(
    truth: dict[str, Any], pred: dict[str, Any]
) -> dict[str, Any]:
    def optional_score(truth_values: set[str], pred_values: set[str]) -> dict[str, Any]:
        if not truth_values:
            return {key: "" for key in ("tp", "fp", "fn", "precision", "recall", "f1")}
        return score_prf(truth_values, pred_values)

    physician = optional_score(medication_set(truth), medication_set(pred))
    herbs = optional_score(herb_set(truth), herb_set(pred))
    truth_medications = medication_set(truth)
    pred_medications = medication_set(pred)

    return {
        "formula_top1_accuracy": formula_top_k_accuracy(truth, pred, 1),
        "formula_top3_accuracy": formula_top_k_accuracy(truth, pred, 3),
        "herb_f1": herbs["f1"],
        "herb_tp": herbs["tp"],
        "herb_fp": herbs["fp"],
        "herb_fn": herbs["fn"],
        "herb_precision": herbs["precision"],
        "herb_recall": herbs["recall"],
        "prescription_jaccard": jaccard_similarity(truth_medications, pred_medications),
        "prescription_intersection": float(len(truth_medications & pred_medications)),
        "prescription_union": float(len(truth_medications | pred_medications)),
        "physician_medication_precision": physician["precision"],
        "physician_medication_recall": physician["recall"],
        "physician_medication_f1": physician["f1"],
    }


def score_medication_prediction_micro(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, float]:
    totals = {"tp": 0, "fp": 0, "fn": 0}
    for truth, pred in pairs:
        truth_medications = medication_set(truth)
        if not truth_medications:
            continue
        scored = score_prf(truth_medications, medication_set(pred))
        totals["tp"] += int(scored["tp"])
        totals["fp"] += int(scored["fp"])
        totals["fn"] += int(scored["fn"])

    return prf_from_counts(totals["tp"], totals["fp"], totals["fn"])


def treatment_overall_f1(
    physician_medication_f1: float | str,
    acupoint_f1: float | str,
) -> float:
    values = [
        float(value)
        for value in (
            physician_medication_f1,
            acupoint_f1,
        )
        if value not in ("", None)
    ]
    return sum(values) / len(values) if values else 0.0


def task_metrics(
    success: int,
    parse_success: int,
    **overrides: Any,
) -> dict[str, Any]:
    return {
        "success": success,
        "parse_success": parse_success,
        **EMPTY_TASK_METRICS,
        **overrides,
    }


def score_case_task(
    task: str, truth: dict[str, Any], pred: dict[str, Any] | None
) -> dict[str, Any]:
    if pred is None:
        return task_metrics(0, 0)

    if task == "diagnosis":
        field_keys = {
            "西醫病名": "western_diagnosis",
            "中醫病名": "chinese_diagnosis",
            "證型": "syndrome",
        }
        overrides: dict[str, Any] = {"precision": "", "recall": ""}
        scored_f1s: list[float] = []
        for field, key in field_keys.items():
            truth_set = diagnosis_field_set(truth, field)
            prefix = "syndrome" if key == "syndrome" else key
            if not truth_set:
                # truth 未標註該欄位時不計分，該欄位留空並排除於平均。
                continue
            scored = score_prf(truth_set, diagnosis_field_set(pred, field))
            field_f1 = float(scored["f1"])
            scored_f1s.append(field_f1)
            if key == "syndrome":
                overrides["syndrome_macro_f1"] = field_f1
                overrides["syndrome_micro_f1"] = field_f1
            else:
                overrides[f"{prefix}_f1"] = field_f1
            overrides[f"{prefix}_tp"] = float(scored["tp"])
            overrides[f"{prefix}_fp"] = float(scored["fp"])
            overrides[f"{prefix}_fn"] = float(scored["fn"])
            overrides[f"{prefix}_precision"] = float(scored["precision"])
            overrides[f"{prefix}_recall"] = float(scored["recall"])
        overall = sum(scored_f1s) / len(scored_f1s) if scored_f1s else ""
        overrides["f1"] = overall
        overrides["diagnosis_overall_f1"] = overall
        return task_metrics(1, 1, **overrides)

    if task == "treatment":
        medication_metrics = score_medication_prediction_pair(truth, pred)
        truth_acupoints = acupoint_set(truth)
        acupoint_f1: float | str = (
            float(score_prf(truth_acupoints, acupoint_set(pred))["f1"])
            if truth_acupoints
            else ""
        )
        return {
            "success": 1,
            "parse_success": 1,
            "precision": medication_metrics["physician_medication_precision"],
            "recall": medication_metrics["physician_medication_recall"],
            "f1": treatment_overall_f1(
                medication_metrics["physician_medication_f1"],
                acupoint_f1,
            ),
            **medication_metrics,
            "acupoint_f1": acupoint_f1,
        }

    return task_metrics(1, 1)


def build_dosage_error_rows(
    profile: str, case_id: str, truth: dict[str, Any], pred: dict[str, Any]
) -> list[dict[str, Any]]:
    truth_doses = dosage_map(truth)
    pred_doses = dosage_map(pred)
    rows: list[dict[str, Any]] = []

    for herb_name in sorted(set(truth_doses) & set(pred_doses)):
        truth_dose = truth_doses[herb_name]
        pred_dose = pred_doses[herb_name]
        if truth_dose == 0:
            continue
        rows.append(
            {
                "profile": profile,
                "case_id": case_id,
                "herb": herb_name,
                "truth_dose": truth_dose,
                "pred_dose": pred_dose,
                "squared_relative_error": ((pred_dose - truth_dose) / truth_dose) ** 2,
            }
        )
    return rows


def compute_nmse(rows: list[dict[str, Any]]) -> float:
    if not rows:
        return 0.0
    return sum(float(row["squared_relative_error"]) for row in rows) / len(rows)


def case_payload_columns(case_payload: dict[str, Any]) -> dict[str, str]:
    return {
        "科別": text_value(case_payload.get("科別")),
        "性別年齡": text_value(case_payload.get("性別年齡")),
        "就診日": text_value(case_payload.get("就診日")),
        "主訴": text_value(case_payload.get("主訴")),
        "現病史": text_value(case_payload.get("現病史")),
        "過去病史": text_value(case_payload.get("過去病史")),
        "四診": text_value(case_payload.get("四診")),
    }


def analysis_review_text(output: dict[str, Any] | None) -> str:
    if output is None:
        return ""
    analysis = output.get("分析討論", {})
    if not isinstance(analysis, dict):
        return ""
    nature = analysis.get("病性", {})
    if not isinstance(nature, dict):
        nature = {}

    return labeled_multiline_text(
        {
            "病因": text_value(analysis.get("病因")),
            "病位": text_value(analysis.get("病位")),
            "解剖位置": text_value(analysis.get("解剖位置")),
            "主證": text_value(nature.get("主證")),
            "次證": text_value(nature.get("次證")),
            "病勢": text_value(analysis.get("病勢")),
        }
    )


def diagnosis_review_text(output: dict[str, Any] | None) -> str:
    if output is None:
        return ""
    diagnosis = output.get("診斷", {})
    if not isinstance(diagnosis, dict):
        return ""
    return labeled_multiline_text(
        {
            "西醫病名": "、".join(
                text_value(item) for item in diagnosis.get("西醫病名") or []
            ),
            "中醫病名": "、".join(
                text_value(item) for item in diagnosis.get("中醫病名") or []
            ),
            "證型": "、".join(
                text_value(item) for item in diagnosis.get("證型") or []
            ),
            "治則": "、".join(
                text_value(item) for item in diagnosis.get("治則") or []
            ),
        }
    )


def prescription_review_text(output: dict[str, Any] | None) -> str:
    if output is None:
        return ""
    treatment = output.get("處方用藥", {})
    if not isinstance(treatment, dict):
        return ""

    medicine = treatment.get("內服藥", {})
    if not isinstance(medicine, dict):
        medicine = {}
    herbs = []
    for item in medicine.get("藥材") or []:
        if not isinstance(item, dict):
            continue
        name = text_value(item.get("名稱"))
        dose = text_value(item.get("克數"))
        herbs.append(f"{name} {dose}".strip())
    fields = {
        "方劑": "、".join(text_value(item) for item in medicine.get("方劑") or []),
        "藥材": "、".join(herbs),
    }
    return labeled_multiline_text(fields)


def build_physician_review_row(
    record: EvalRecord,
    flattened_pred: dict[str, str],
) -> dict[str, Any]:
    case_payload = record.truth_json.get("_case_payload", {})
    return {
        "reasoning_effort": record.reasoning_effort,
        "profile": record.profile,
        "case_id": record.case_id,
        **case_payload_columns(case_payload if isinstance(case_payload, dict) else {}),
        "AI 產生的診斷": diagnosis_review_text(record.pred_json),
        "AI 產生的處方用藥": prescription_review_text(record.pred_json),
        "AI 產生的分析討論": analysis_review_text(record.pred_json)
        or flattened_pred["analysis"],
        "LLM-as-a-Judge": "",
        "醫師評估": "",
        "醫師評語": "",
    }


def build_report_sheets(records: list[EvalRecord]) -> dict[str, list[dict[str, Any]]]:
    summary_rows: list[dict[str, Any]] = []
    calculation_rows: list[dict[str, Any]] = []
    detail_rows: list[dict[str, Any]] = []
    error_rows: list[dict[str, Any]] = []
    output_rows: list[dict[str, Any]] = []
    dosage_rows: list[dict[str, Any]] = []
    physician_review_rows: list[dict[str, Any]] = []

    for record in records:
        metrics = score_case_task(record.task, record.truth_json, record.pred_json)
        flattened_truth = flatten_case_output(record.truth_json)
        flattened_pred = (
            flatten_case_output(record.pred_json)
            if record.pred_json
            else {key: record.output_text for key in OUTPUT_KEYS}
        )

        detail_row = {
            "reasoning_effort": record.reasoning_effort,
            "profile": record.profile,
            "case_id": record.case_id,
            "task": record.task,
            "error_type": record.error_type,
            **metrics,
        }
        detail_rows.append(detail_row)

        if record.error_type != "normal":
            error_rows.append(
                {
                    "profile": record.profile,
                    "reasoning_effort": record.reasoning_effort,
                    "case_id": record.case_id,
                    "task": record.task,
                    "error_type": record.error_type,
                    "output": record.output_text,
                    "raw_response": record.raw_response,
                }
            )

        output_rows.append(
            {
                "profile": record.profile,
                "reasoning_effort": record.reasoning_effort,
                "case_id": record.case_id,
                "task": record.task,
                "error_type": record.error_type,
                "truth": flattened_truth[record.task],
                "output": flattened_pred[record.task],
                "raw_response": record.raw_response,
            }
        )

        if record.task == "treatment" and record.pred_json is not None:
            dosage_rows.extend(
                build_dosage_error_rows(
                    record.profile, record.case_id, record.truth_json, record.pred_json
                )
            )

        if record.task == "analysis":
            physician_review_rows.append(
                build_physician_review_row(record, flattened_pred)
            )

    for profile in ACTIVE_EVAL_PROFILES:
        for task in OUTPUT_KEYS:
            scoped = [
                row
                for row in detail_rows
                if row["profile"] == profile and row["task"] == task
            ]
            if not scoped:
                continue

            successful = [row for row in scoped if row["success"] == 1]
            summary: dict[str, Any] = {
                "reasoning_effort": scoped[0]["reasoning_effort"],
                "profile": profile,
                "task": task,
                "case_count": len(scoped),
                "success_rate": sum(int(row["success"]) for row in scoped)
                / len(scoped),
                "parse_success_rate": sum(int(row["parse_success"]) for row in scoped)
                / len(scoped),
                "diagnosis_avg_f1": "",
                "prescription_avg_f1": "",
                "avg_accuracy_top1": "",
                "avg_accuracy_top3": "",
                "western_hit_rate": "",
                "chinese_hit_rate": "",
                "syndrome_hit_rate": "",
            }

            if task == "analysis":
                calculation_rows.append(
                    {
                        "reasoning_effort": scoped[0]["reasoning_effort"],
                        "profile": profile,
                        "task": task,
                        "primary_metric": "Physician rubric score",
                        "physician_rubric_score": "",
                        "safety_violation_rate": "",
                    }
                )
            elif task == "treatment":
                physician_medication_f1 = average(
                    successful, "physician_medication_f1"
                )
                acupoint_f1 = average(successful, "acupoint_f1")
                summary.update(
                    {
                        "prescription_avg_f1": treatment_overall_f1(
                            physician_medication_f1,
                            acupoint_f1,
                        ),
                        "avg_accuracy_top1": average(successful, "formula_top1_accuracy"),
                        "avg_accuracy_top3": average(successful, "formula_top3_accuracy"),
                    }
                )
                calculation_rows.append(
                    {
                        "reasoning_effort": scoped[0]["reasoning_effort"],
                        "profile": profile,
                        "task": task,
                        "primary_metric": (
                            "formula Top-1/Top-3, Herb-F1, Jaccard, physician "
                            "medication F1, acupoint F1"
                        ),
                        "formula_top1_accuracy": average(
                            successful, "formula_top1_accuracy"
                        ),
                        "formula_top3_accuracy": average(
                            successful, "formula_top3_accuracy"
                        ),
                        "herb_f1": average(successful, "herb_f1"),
                        "prescription_jaccard": average(
                            successful, "prescription_jaccard"
                        ),
                        "physician_medication_f1": physician_medication_f1,
                        "acupoint_f1": acupoint_f1,
                        "prescription_avg_f1": summary["prescription_avg_f1"],
                        "safety_violation_rate": "",
                    }
                )
            else:
                diagnosis_pairs = [
                    (record.truth_json, record.pred_json)
                    for record in records
                    if record.profile == profile
                    and record.task == task
                    and record.pred_json is not None
                ]
                syndrome_micro = score_field_micro(diagnosis_pairs, "證型")
                def hit_rate(rows: list[dict[str, Any]], key: str) -> Any:
                    scored = [
                        row for row in rows if row.get(key) not in ("", None)
                    ]
                    if not scored:
                        return ""
                    return sum(
                        1 for row in scored if float(row[key]) > 0
                    ) / len(scored)

                summary.update(
                    {
                        "diagnosis_avg_f1": average(
                            successful, "diagnosis_overall_f1"
                        ),
                        "western_hit_rate": hit_rate(
                            successful, "western_diagnosis_tp"
                        ),
                        "chinese_hit_rate": hit_rate(
                            successful, "chinese_diagnosis_tp"
                        ),
                        "syndrome_hit_rate": hit_rate(successful, "syndrome_tp"),
                    }
                )
                calculation_rows.append(
                    {
                        "reasoning_effort": scoped[0]["reasoning_effort"],
                        "profile": profile,
                        "task": task,
                        "primary_metric": (
                            "western Macro-F1, chinese Macro-F1, "
                            "syndrome Macro/Micro-F1, diagnosis avg F1"
                        ),
                        "western_diagnosis_macro_f1": average(
                            successful, "western_diagnosis_f1"
                        ),
                        "chinese_diagnosis_macro_f1": average(
                            successful, "chinese_diagnosis_f1"
                        ),
                        "syndrome_macro_f1": average(
                            successful, "syndrome_macro_f1"
                        ),
                        "syndrome_micro_f1": syndrome_micro["f1"],
                        "diagnosis_avg_f1": summary["diagnosis_avg_f1"],
                    }
                )

            summary_rows.append(summary)

    return {
        "summary": summary_rows,
        "calculations": calculation_rows,
        "details": detail_rows,
        "errors": error_rows,
        "outputs": output_rows,
        "dosage": dosage_rows,
        "醫師評估分析": physician_review_rows,
    }


def average(rows: list[dict[str, Any]], key: str) -> float:
    values = [float(row[key]) for row in rows if row.get(key) not in ("", None)]
    return sum(values) / len(values) if values else 0.0


def apply_worksheet_formatting(
    worksheet: Any,
    headers: list[str],
    rows: list[dict[str, Any]],
    sheet_name: str,
) -> None:
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    header_alignment = Alignment(
        horizontal="center", vertical="center", wrap_text=True
    )
    text_alignment = Alignment(vertical="top", wrap_text=True)

    worksheet.freeze_panes = "A2"
    worksheet.row_dimensions[1].height = 28
    for cell in worksheet[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = header_alignment

    is_physician_review = sheet_name == PHYSICIAN_REVIEW_SHEET
    if is_physician_review:
        worksheet.auto_filter.ref = worksheet.dimensions

    for row_number in range(2, len(rows) + 2):
        worksheet.row_dimensions[row_number].height = 120 if is_physician_review else 36
        for cell in worksheet[row_number]:
            cell.alignment = text_alignment

    for index, header in enumerate(headers, start=1):
        column_letter = get_column_letter(index)
        if is_physician_review and header in PHYSICIAN_REVIEW_COLUMN_WIDTHS:
            width = PHYSICIAN_REVIEW_COLUMN_WIDTHS[header]
        else:
            max_length = max(
                [len(str(header))]
                + [min(len(str(row.get(header, ""))), 80) for row in rows]
            )
            width = min(max(max_length + 2, 12), 60)

        worksheet.column_dimensions[column_letter].width = width


def build_results_path(source_stem: str, reasoning_effort: str) -> Path:
    return RESULTS_DIR / f"{EVAL_RUN_DATE}-{source_stem}-{reasoning_effort}.xlsx"


def load_testing_cases(data_dir: Path = TESTING_DATA_DIR) -> list[EvalCase]:
    cases: list[EvalCase] = []

    for json_path in sorted(
        path for path in data_dir.glob("*.json") if not path.name.endswith(".outputs.json")
    ):
        records = json.loads(json_path.read_text(encoding="utf-8"))
        if not isinstance(records, list):
            raise ValueError(f"{json_path} must be JSON array")

        for row_number, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                continue

            case_payload = require_object(
                record.get("病例資料"), f"{json_path}:{row_number}.病例資料"
            )
            truth_json = normalize_case_output(
                record.get("標準輸出"), f"{json_path}:{row_number}.標準輸出"
            )

            case_id = (
                text_value(record.get("病例編號")) or f"{json_path.stem}-{row_number}"
            )
            department = text_value(case_payload.get("科別"))

            truth_with_case_payload = json.loads(
                json.dumps(truth_json, ensure_ascii=False)
            )
            truth_with_case_payload["_case_payload"] = case_payload

            cases.append(
                EvalCase(
                    case_id=case_id,
                    source_stem=json_path.stem.removesuffix(".outputs"),
                    department=department,
                    case_payload=case_payload,
                    truth_json=truth_with_case_payload,
                )
            )

    return cases


async def evaluate_case_profile(
    case: EvalCase, profile: str, reasoning_effort: str
) -> tuple[dict[str, Any] | None, str, str]:
    prompt = build_case_context(case, profile)
    log_text(f"case={case.case_id} profile={profile} prompt", prompt)

    if profile == "external_rag":
        return await asyncio.to_thread(evaluate_rag_profile, case, prompt)

    for attempt in range(1, EVAL_PROFILE_RETRIES + 2):
        result = await evaluate_case_profile_attempt(
            case, profile, reasoning_effort, prompt, attempt
        )
        if result[2] == "normal" or attempt > EVAL_PROFILE_RETRIES:
            return result
        LOGGER.warning(
            "case=%s profile=%s attempt=%s failed error_type=%s retrying",
            case.case_id,
            profile,
            attempt,
            result[2],
        )

    return None, "ERROR: profile evaluation did not run", "runtime_error"


def evaluate_rag_profile(
    case: EvalCase, case_text: str
) -> tuple[dict[str, Any] | None, str, str]:
    payload = json.dumps(
        {"case_text": case_text},
        ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        RAG_API_URL,
        data=payload,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "curl/8.7.1",
            "X-API-Key": RAG_API_KEY,
        },
        method="POST",
    )

    try:
        LOGGER.info("case=%s profile=%s start", case.case_id, "external_rag")
        with urlopen(request, timeout=EVAL_TIMEOUT_SECONDS) as response:
            response_text = response.read().decode("utf-8", errors="replace")
    except TimeoutError as exc:
        LOGGER.exception("case=%s profile=%s timeout", case.case_id, "external_rag")
        return None, f"ERROR: TimeoutError: {exc}", "timeout"
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        error_text = f"ERROR: HTTPError: status={exc.code} {body}"
        LOGGER.error(
            "case=%s profile=%s http_error status=%s body=%s",
            case.case_id,
            "external_rag",
            exc.code,
            body[:1000],
        )
        return None, error_text, "runtime_error"
    except URLError as exc:
        LOGGER.exception("case=%s profile=%s connection_error", case.case_id, "external_rag")
        return None, f"ERROR: Connection error: {exc}", "connection_error"
    except Exception as exc:
        LOGGER.exception("case=%s profile=%s runtime_error", case.case_id, "external_rag")
        return None, f"ERROR: {type(exc).__name__}: {exc}", "runtime_error"

    pred_json = normalize_rag_response(response_text)
    raw_response = json.dumps(pred_json, ensure_ascii=False)
    log_text(f"case={case.case_id} profile=external_rag raw_response", response_text)
    log_json(f"case={case.case_id} profile=external_rag parsed_output", pred_json)
    return pred_json, raw_response, "normal"


async def evaluate_case_profile_attempt(
    case: EvalCase,
    profile: str,
    reasoning_effort: str,
    prompt: str,
    attempt: int,
) -> tuple[dict[str, Any] | None, str, str]:
    process: asyncio.subprocess.Process | None = None
    eval_session_id = (
        f"{case.case_id}__{profile}__{reasoning_effort}__attempt-{attempt}"
    )
    try:
        LOGGER.info(
            "case=%s profile=%s attempt=%s eval_session_id=%s start",
            case.case_id,
            profile,
            attempt,
            eval_session_id,
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(COPILOT_CLI_PATH),
            "--profile",
            profile,
            "--reasoning-effort",
            reasoning_effort,
            "--timeout",
            str(EVAL_TIMEOUT_SECONDS),
            "--eval-session-id",
            eval_session_id,
            "--case-id",
            case.case_id,
            "--task",
            EVAL_TASK,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        stdout, stderr = await asyncio.wait_for(
            process.communicate(prompt.encode("utf-8")),
            timeout=EVAL_TIMEOUT_SECONDS + 30,
        )
    except TimeoutError as exc:
        error_text = f"ERROR: TimeoutError: {exc}"
        LOGGER.exception(
            "case=%s profile=%s attempt=%s timeout",
            case.case_id,
            profile,
            attempt,
        )
        return None, error_text, "timeout"
    except Exception as exc:
        error_text = f"ERROR: {type(exc).__name__}: {exc}"
        LOGGER.exception(
            "case=%s profile=%s attempt=%s runtime_error",
            case.case_id,
            profile,
            attempt,
        )
        return None, error_text, "runtime_error"
    finally:
        # 連同 CLI 底下的 copilot 子程序整組砍掉；Ctrl+C（CancelledError）也會走到這裡
        if process is not None and process.returncode is None:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                process.kill()
            await process.wait()

    response_text = stdout.decode("utf-8", errors="replace")
    stderr_text = stderr.decode("utf-8", errors="replace")
    if process.returncode != 0:
        error_text = (
            f"ERROR: CalledProcessError: returncode={process.returncode} "
            f"{stderr_text or response_text}"
        )
        error_type = classify_error_type(error_text)
        LOGGER.error(
            "case=%s profile=%s attempt=%s error_type=%s",
            case.case_id,
            profile,
            attempt,
            error_type,
        )
        return None, error_text, error_type

    log_text(
        f"case={case.case_id} profile={profile} attempt={attempt} raw_response",
        response_text,
    )
    parsed, status = parse_model_output(response_text)
    if parsed is None:
        error_type = classify_error_type(f"ERROR: {status}")
        LOGGER.warning(
            "case=%s profile=%s attempt=%s parse_failed error_type=%s status=%s",
            case.case_id,
            profile,
            attempt,
            error_type,
            status,
        )
        return None, response_text, error_type

    LOGGER.info(
        "case=%s profile=%s attempt=%s parse_success",
        case.case_id,
        profile,
        attempt,
    )
    log_json(
        f"case={case.case_id} profile={profile} attempt={attempt} parsed_output",
        parsed,
    )
    return parsed, response_text, "normal"


ALL_CASES: list[EvalCase] = []
CASES_LOADED = False


def parse_reasoning_efforts(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def read_xlsx_sheet(output_path: Path, sheet_name: str) -> list[dict[str, Any]]:
    if not output_path.exists():
        return []

    try:
        workbook = load_workbook(output_path, read_only=True, data_only=True)
    except (BadZipFile, KeyError, OSError) as exc:
        raise InvalidReportError(
            f"{output_path} 不是可讀取的 xlsx 報表；"
            "請刪除損壞檔案或改用有效報表後再續跑。"
        ) from exc
    try:
        if sheet_name not in workbook.sheetnames:
            return []
        worksheet = workbook[sheet_name]
        rows = worksheet.iter_rows(values_only=True)
        headers = [str(value or "") for value in next(rows, ())]
        return [
            {header: value for header, value in zip(headers, row, strict=False)}
            for row in rows
        ]
    finally:
        workbook.close()



REPORTS_DIR = RESULTS_DIR
CASE_BY_ID: dict[str, EvalCase] = {}


def ensure_testing_cases_loaded() -> list[EvalCase]:
    """只在真正執行 AI 跑分時讀取 testing JSON。"""
    global ALL_CASES, CASES_LOADED, CASE_BY_ID
    if not CASES_LOADED:
        ALL_CASES = load_testing_cases()
        CASE_BY_ID = {case.case_id: case for case in ALL_CASES}
        CASES_LOADED = True
    return ALL_CASES

# 每個 effort 一份共享狀態：報告路徑、載入的舊記錄、是否已備份。
RUN_STATE: dict[str, dict[str, Any]] = {}


@pytest.fixture(scope="session", autouse=True)
def flush_eval_reports() -> Any:
    """Build and write each effort workbook once after all evaluated cases."""
    yield
    for state in RUN_STATE.values():
        records = state.get("records")
        if records is None or not state.get("dirty"):
            continue
        report_path: Path = state["path"]
        write_xlsx_report(
            report_path,
            build_report_sheets(records),
        )
        print(f"\n評估報表已寫回 {report_path}")


def infer_reasoning_effort(report_path: Path) -> str:
    return report_path.stem.rsplit("-", 1)[-1]


def infer_report_department(report_path: Path) -> str:
    """Extract the department from ``YYYY-MM-DD-<department>-<effort>.xlsx``."""
    stem = report_path.stem
    prefix = re.match(r"^\d{4}-\d{2}-\d{2}-(?P<department>.+)-[^-]+$", stem)
    return prefix.group("department") if prefix else ""


def report_status(report_path: Path) -> dict[str, dict[str, set[str]]]:
    """回傳每個 case 的 profile 狀態：{case_id: {"normal": {...}, "error": {...}}}。

    normal = 該 profile 的三個 task 全部 error_type == normal。
    """
    seen: dict[str, dict[str, dict[str, str]]] = {}
    for row in read_xlsx_sheet(report_path, "outputs"):
        case_id = text_value(row.get("case_id"))
        profile = text_value(row.get("profile"))
        task = text_value(row.get("task"))
        error_type = text_value(row.get("error_type")) or "normal"
        if case_id not in CASE_BY_ID or profile not in EVAL_PROFILES:
            continue
        if task not in OUTPUT_KEYS:
            continue
        seen.setdefault(case_id, {}).setdefault(profile, {})[task] = error_type

    status: dict[str, dict[str, set[str]]] = {}
    for case_id, profiles in seen.items():
        entry = {"normal": set(), "error": set()}
        for profile, tasks in profiles.items():
            if len(tasks) == len(OUTPUT_KEYS) and all(
                value == "normal" for value in tasks.values()
            ):
                entry["normal"].add(profile)
            else:
                entry["error"].add(profile)
        status[case_id] = entry
    return status


def profiles_to_run(
    case_id: str,
    status: dict[str, dict[str, set[str]]],
    *,
    error_only: bool = False,
    enabled_profiles: tuple[str, ...] = ACTIVE_EVAL_PROFILES,
) -> tuple[str, ...]:
    entry = status.get(case_id, {"normal": set(), "error": set()})
    if error_only:
        return tuple(profile for profile in enabled_profiles if profile in entry["error"])
    pending = [
        profile for profile in enabled_profiles if profile not in entry["normal"]
    ]
    return tuple(pending)


def load_report_records(report_path: Path, reasoning_effort: str) -> list[EvalRecord]:
    records: list[EvalRecord] = []
    if not report_path.exists():
        return records
    for row in read_xlsx_sheet(report_path, "outputs"):
        case_id = text_value(row.get("case_id"))
        task = text_value(row.get("task"))
        profile = text_value(row.get("profile"))
        raw_response = text_value(row.get("raw_response"))
        error_type = text_value(row.get("error_type")) or "normal"
        case = CASE_BY_ID.get(case_id)
        if case is None or task not in OUTPUT_KEYS or profile not in EVAL_PROFILES:
            continue

        pred_json = None
        if error_type == "normal" and raw_response:
            pred_json, _ = parse_model_output(raw_response)
        records.append(
            EvalRecord(
                reasoning_effort=reasoning_effort,
                profile=profile,
                case_id=case_id,
                task=task,
                truth_json=case.truth_json,
                pred_json=pred_json,
                output_text=text_value(row.get("output")),
                raw_response=raw_response,
                error_type=error_type,
            )
        )
    return records


def records_for_profile(
    case: EvalCase, profile: str, reasoning_effort: str
) -> list[EvalRecord]:
    pred_json, raw_response, error_type = asyncio.run(
        evaluate_case_profile(case, profile, reasoning_effort)
    )
    records: list[EvalRecord] = []
    for task in OUTPUT_KEYS:
        output_text = (
            raw_response
            if pred_json is None
            else flatten_case_output(pred_json)[task]
        )
        records.append(
            EvalRecord(
                reasoning_effort=reasoning_effort,
                profile=profile,
                case_id=case.case_id,
                task=task,
                truth_json=case.truth_json,
                pred_json=pred_json,
                output_text=output_text,
                raw_response=raw_response,
                error_type=error_type,
            )
        )
    return records


async def records_for_case(
    case: EvalCase, run_profiles: tuple[str, ...], reasoning_effort: str
) -> list[EvalRecord]:
    records: list[EvalRecord] = []
    for profile in run_profiles:
        pred_json, raw_response, error_type = await evaluate_case_profile(
            case, profile, reasoning_effort
        )
        for task in OUTPUT_KEYS:
            output_text = (
                raw_response
                if pred_json is None
                else flatten_case_output(pred_json)[task]
            )
            records.append(
                EvalRecord(
                    reasoning_effort=reasoning_effort,
                    profile=profile,
                    case_id=case.case_id,
                    task=task,
                    truth_json=case.truth_json,
                    pred_json=pred_json,
                    output_text=output_text,
                    raw_response=raw_response,
                    error_type=error_type,
                )
            )
    return records


async def records_for_batch(
    cases: list[tuple[EvalCase, tuple[str, ...]]], reasoning_effort: str
) -> list[EvalRecord]:
    batches = await asyncio.gather(
        *(records_for_case(case, profiles, reasoning_effort) for case, profiles in cases)
    )
    return [record for batch in batches for record in batch]


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if not {"reasoning_effort", "run_key", "case_batch"}.issubset(
        metafunc.fixturenames
    ):
        return

    if metafunc.config.getoption("collectonly"):
        metafunc.parametrize(
            "reasoning_effort,run_key,case_batch",
            [("collect-only", "", [])],
            ids=["ai-eval"],
        )
        return

    marker_expression = str(metafunc.config.option.markexpr)
    if marker_expression and "ai_eval" not in marker_expression:
        metafunc.parametrize(
            "reasoning_effort,run_key,case_batch",
            [("not-selected", "", [])],
            ids=["not-ai-eval"],
        )
        return

    all_cases = ensure_testing_cases_loaded()

    retry_report = str(metafunc.config.getoption("--retry-report"))
    continue_report = bool(metafunc.config.getoption("continue_report"))
    scenarios: list[
        tuple[str, str, Path, list[tuple[EvalCase, tuple[str, ...]]]]
    ] = []

    if retry_report:
        report_path = Path(retry_report)
        efforts = [infer_reasoning_effort(report_path)]
        paths = {efforts[0]: report_path}
        report_case_ids = {
            text_value(row.get("case_id"))
            for row in read_xlsx_sheet(report_path, "outputs")
            if text_value(row.get("case_id"))
        }
        cases_to_run = [
            case
            for case in all_cases
            if case.case_id in report_case_ids
        ]
        case_groups = {str(report_path): cases_to_run}
    else:
        efforts = parse_reasoning_efforts(
            str(metafunc.config.getoption("--reasoning-efforts"))
        )
        case_groups: dict[str, list[EvalCase]] = {}
        for case in all_cases:
            case_groups.setdefault(case.source_stem, []).append(case)
        if continue_report:
            LOGGER.info(
                "--continue enabled: using today's report paths for unfinished cases"
            )

    case_concurrency = max(1, int(metafunc.config.getoption("--case-concurrency")))
    error_only = bool(metafunc.config.getoption("--error-only"))
    for effort in efforts:
        if effort not in EVAL_REASONING_EFFORTS:
            continue
        for source_stem, cases_to_run in case_groups.items():
            report_path = (
                paths[effort]
                if retry_report
                else build_results_path(source_stem, effort)
            )
            run_key = str(report_path)
            RUN_STATE[run_key] = {
                "path": report_path,
                "records": None,
                "backed_up": False,
                "dirty": False,
            }
            try:
                status = report_status(report_path) if report_path.exists() else {}
            except InvalidReportError as exc:
                raise pytest.UsageError(str(exc)) from None
            pending_cases: list[tuple[EvalCase, tuple[str, ...]]] = []
            for case in cases_to_run:
                pending = profiles_to_run(
                    case.case_id,
                    status,
                    error_only=error_only,
                    enabled_profiles=ACTIVE_EVAL_PROFILES,
                )
                if pending:
                    pending_cases.append((case, pending))

            for offset in range(0, len(pending_cases), case_concurrency):
                scenarios.append(
                    (
                        effort,
                        run_key,
                        report_path,
                        pending_cases[offset : offset + case_concurrency],
                    )
                )

    metafunc.parametrize(
        "reasoning_effort,run_key,case_batch",
        [(effort, run_key, batch) for effort, run_key, _path, batch in scenarios],
        ids=[
            f"{Path(run_key).stem}-batch-{index + 1}"
            for index, (_effort, run_key, _path, _batch) in enumerate(scenarios)
        ],
    )


@pytest.mark.integration
def test_case_eval(
    reasoning_effort: str,
    run_key: str,
    case_batch: list[tuple[EvalCase, tuple[str, ...]]],
) -> None:
    configure_eval_file_logging()
    state = RUN_STATE[run_key]
    report_path: Path = state["path"]

    if state["records"] is None:
        state["records"] = load_report_records(report_path, reasoning_effort)
    if not state["backed_up"] and report_path.exists():
        shutil.copy2(report_path, report_path.with_suffix(report_path.suffix + ".bak"))
        state["backed_up"] = True

    new_records = asyncio.run(records_for_batch(case_batch, reasoning_effort))

    replaced_keys = {(record.profile, record.case_id) for record in new_records}
    state["records"] = [
        record
        for record in state["records"]
        if (record.profile, record.case_id) not in replaced_keys
    ] + new_records

    write_xlsx_report(report_path, build_report_sheets(state["records"]))
    state["dirty"] = False
    print(
        f"\nbatch={[case.case_id for case, _ in case_batch]} "
        f"error_types={[r.error_type for r in new_records]} 已寫回 {report_path}"
    )

    failed = [r for r in new_records if r.error_type != "normal"]
    assert not failed, (
        f"cases={[case.case_id for case, _ in case_batch]} 執行後仍失敗: "
        f"{[(r.profile, r.task, r.error_type) for r in failed]}"
    )
