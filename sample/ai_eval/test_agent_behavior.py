"""Agent 工具調用行為分析（純報表型，含 log parser）。

解析 patient_wiki_copilot_cli.log，計算各 session 的期望工具調用率、
工具成功率、profile-specific query workflow 與來源邊界分析，輸出
training/reports/<date>-agent-behavior-analysis.xlsx。
目前只涵蓋 clinical_skills CLI profile；其他 profile 不納入 runtime 評估。
external_rag 不經 copilot runtime，不在此分析範圍。
報表永遠 pass，不設門檻。

直接執行：pytest training/tests/ai_eval/test_agent_behavior.py -s
可選過濾：--log-since 2026-07-09T22 --log-exclude-enumeration

報表以 query rules、來源邊界、必要 skill、輸出 schema 與 query hard success
分層呈現；不要求 rules/router-rules.md。
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import pytest
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter


pytestmark = pytest.mark.ai_eval

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_LOG_PATH = REPO_ROOT / "logs" / "patient_wiki_copilot_cli.log"
REPORTS_DIR = REPO_ROOT / "training" / "reports"
RUN_DATE = datetime.now().astimezone().date().isoformat()
ACTIVE_PROFILES = {"clinical_skills"}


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



TIMESTAMP_PREFIX = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \[")
RECORD_BODY = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \[\w+\] [\w.]+: (?P<body>.*)$", re.S
)
EXIT_CODE_PATTERN = re.compile(r"<exited with exit code (\d+)>")
VIEW_DIFF_PATH_PATTERN = re.compile(r"diff --git a/(\S+) b/")
NO_SUCH_FILE_PATTERN = re.compile(r"No such file or directory")

TERMINOLOGY_SKILL = "tcm-terminology-lookup"
QUERY_RULES_FILENAME = "query-rules.md"
ENUMERATION_THRESHOLD = 3

# 固定追蹤的兩個本機查詢型 skill（見 skills/README.md）
QUERY_SKILLS = {
    "icd_lookup": "icd-lookup",
    "terminology_lookup": TERMINOLOGY_SKILL,
}
STANDARD_LOOKUP_SKILLS = set(QUERY_SKILLS.values())


@dataclass(slots=True)
class ToolCall:
    tool_call_id: str
    tool_name: str
    arguments: Any = None
    success: bool | None = None
    result_text: str = ""
    exit_code: int | None = None


@dataclass(slots=True)
class LogSession:
    session_id: str
    session_time: str
    profile: str
    task: str = "query"
    eval_session_id: str = ""
    case_id: str = ""
    reasoning_effort: str = ""
    prompt: str = ""
    response: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    loaded_skills: list[str] = field(default_factory=list)
    skill_invocations: list[str] = field(default_factory=list)
    saw_skills_loaded: bool = False
    errors: int = 0
    finished: bool = False

    @property
    def key(self) -> str:
        return self.session_id


def iter_log_records(path: Path) -> Iterator[str]:
    """以時間戳前綴切 record；非前綴行（多行 prompt / result）併入前一筆。"""
    current: list[str] = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if TIMESTAMP_PREFIX.match(line):
                if current:
                    yield "".join(current).rstrip("\n")
                current = [line]
            elif current:
                current.append(line)
    if current:
        yield "".join(current).rstrip("\n")


def record_body(record: str) -> str:
    match = RECORD_BODY.match(record)
    return match.group("body") if match else record


def parse_scalar_field(body: str, name: str) -> str:
    """取 name=<token> 形式的欄位（不含引號的簡單值）。"""
    match = re.search(rf"\b{re.escape(name)}=(\S+)", body)
    return match.group(1) if match else ""


def parse_repr_field(body: str, name: str) -> Any:
    """取 name=<python repr> 欄位（'...'、\"...\" 或 dict repr），還原成物件。"""
    match = re.search(rf"\b{re.escape(name)}=", body)
    if not match:
        return None
    rest = body[match.end() :]
    # 欄位後面可能還接著其他 key=value，由長到短嘗試截斷點直到可解析。
    for end in _candidate_ends(rest):
        candidate = rest[:end]
        for trim in range(0, min(2, len(candidate)) + 1):
            value = candidate[:-trim] if trim else candidate
            try:
                return ast.literal_eval(value)
            except (ValueError, SyntaxError):
                continue
    return None


def _candidate_ends(text: str) -> Iterator[int]:
    """由長到短嘗試的截斷點：完整字串、每個「 key=」邊界之前。"""
    yield len(text)
    for match in re.finditer(r" \w+=", text):
        yield match.start()


def parse_exit_code(result_text: str) -> int | None:
    matches = EXIT_CODE_PATTERN.findall(result_text)
    return int(matches[-1]) if matches else None


def parse_log(path: Path) -> list[LogSession]:
    sessions: dict[str, LogSession] = {}
    pending_calls: dict[tuple[str, str], ToolCall] = {}

    for record in iter_log_records(path):
        body = record_body(record)
        session_time = parse_scalar_field(body, "session_time")
        profile = parse_scalar_field(body, "profile")
        if not session_time or not profile:
            continue
        session_id = parse_scalar_field(body, "session_id") or f"{session_time}:{profile}"
        eval_session_id = parse_scalar_field(body, "eval_session_id")
        case_id = parse_scalar_field(body, "case_id")
        task = parse_scalar_field(body, "task") or "query"
        key = session_id

        if body.startswith(("run_start", "session_start")):
            session = sessions.setdefault(
                key,
                LogSession(
                    session_id,
                    session_time,
                    profile,
                    task=task,
                    eval_session_id=eval_session_id,
                    case_id=case_id,
                ),
            )
            session.eval_session_id = eval_session_id or session.eval_session_id
            session.case_id = case_id or session.case_id
            session.task = task or session.task
            session.reasoning_effort = parse_scalar_field(body, "reasoning_effort")
            prompt_match = re.search(r"prompt:\n(.*)$", body, re.S)
            if prompt_match:
                session.prompt = prompt_match.group(1)
            continue

        if body.startswith(("run_finish", "session_finish")):
            session = sessions.get(key)
            if session:
                session.finished = True
                session.response = str(parse_repr_field(body, "response") or "")
            continue

        if not body.startswith("event "):
            continue
        session = sessions.setdefault(
            key,
            LogSession(
                session_id,
                session_time,
                profile,
                task=task,
                eval_session_id=eval_session_id,
                case_id=case_id,
            ),
        )
        session.eval_session_id = eval_session_id or session.eval_session_id
        session.case_id = case_id or session.case_id
        session.task = task or session.task
        event_type = parse_scalar_field(body, "event")

        if event_type == "tool.execution_start":
            tool_call_id = parse_repr_field(body, "tool_call_id") or ""
            tool_name = parse_repr_field(body, "tool_name") or ""
            call = ToolCall(
                tool_call_id=str(tool_call_id),
                tool_name=str(tool_name),
                arguments=parse_repr_field(body, "arguments"),
            )
            session.tool_calls.append(call)
            pending_calls[(session_id, call.tool_call_id)] = call
        elif event_type == "tool.execution_complete":
            tool_call_id = str(parse_repr_field(body, "tool_call_id") or "")
            success_text = parse_scalar_field(body, "success")
            result_text = str(parse_repr_field(body, "result") or "")
            call = pending_calls.get((session_id, tool_call_id))
            if call is None:
                call = ToolCall(tool_call_id=tool_call_id, tool_name="")
                session.tool_calls.append(call)
            call.success = success_text == "True"
            call.result_text = result_text
            call.exit_code = parse_exit_code(result_text)
        elif event_type == "skill.invoked":
            name = parse_repr_field(body, "name")
            if name:
                session.skill_invocations.append(str(name))
        elif event_type == "session.skills_loaded":
            session.saw_skills_loaded = True
            names = parse_repr_field(body, "skills") or re.findall(
                r"SkillsLoadedSkill\([^)]*\bname='([^']+)'", body
            )
            for name in names:
                if name and name not in session.loaded_skills:
                    session.loaded_skills.append(str(name))
        elif event_type == "session.error":
            session.errors += 1

    return list(sessions.values())




def call_target_path(call: ToolCall) -> str:
    """view/grep 讀取目標：新格式取 arguments 的 path，舊格式從 result diff 反推。"""
    if isinstance(call.arguments, dict):
        for field_name in ("path", "file_path", "filePath", "pattern"):
            value = call.arguments.get(field_name)
            if value:
                return str(value)
    match = VIEW_DIFF_PATH_PATTERN.search(call.result_text)
    return match.group(1) if match else ""


def read_query_rules(session: LogSession) -> bool:
    expected_path = f"cmu_patient_wiki/{session.profile}/rules/{QUERY_RULES_FILENAME}"
    for call in session.tool_calls:
        if call.tool_name not in ("view", "grep"):
            continue
        target_path = call_target_path(call)
        if target_path == f"rules/{QUERY_RULES_FILENAME}" or target_path.endswith(
            expected_path
        ):
            return True
        # 舊格式 view 的 result content 即檔案內容，diff 表頭在 detailed_content
        if (
            call.tool_name == "view"
            and QUERY_RULES_FILENAME in call.result_text
            and "diff --git" in call.result_text
        ):
            return True
    return False


def session_invoked_skills(session: LogSession) -> set[str]:
    """合併三種 skill 調用來源：skill.invoked event、skill tool、bash `bun run <skill>`。"""
    invoked = set(session.skill_invocations)
    for call in session.tool_calls:
        if call.tool_name == "skill" and isinstance(call.arguments, dict):
            name = call.arguments.get("skill")
            if name:
                invoked.add(str(name))
        elif call.tool_name == "bash" and isinstance(call.arguments, dict):
            command = str(call.arguments.get("command") or "")
            for skill in QUERY_SKILLS.values():
                if f"bun run {skill}" in command:
                    invoked.add(skill)
    return invoked


def invoked_skill(session: LogSession, skill: str) -> bool | None:
    if session.profile != "clinical_skills":
        return None
    return skill in session_invoked_skills(session)


def loaded_skill(session: LogSession, skill: str) -> bool | None:
    """Only a skills-loaded event can prove that a skill was available."""
    if session.profile != "clinical_skills" or not session.saw_skills_loaded:
        return None
    return skill in session.loaded_skills


def missing_query_skills(session: LogSession) -> str:
    if session.profile != "clinical_skills" or not session.saw_skills_loaded:
        return ""
    return ", ".join(
        skill for skill in QUERY_SKILLS.values() if skill not in session.loaded_skills
    )


def invoked_terminology_skill(session: LogSession) -> bool | None:
    if session.profile != "clinical_skills":
        return None
    return invoked_skill(session, TERMINOLOGY_SKILL)


def detect_patient_enumeration(session: LogSession) -> bool:
    misses = sum(
        1
        for call in session.tool_calls
        if call.tool_name == "bash" and NO_SUCH_FILE_PATTERN.search(call.result_text)
    )
    return misses >= ENUMERATION_THRESHOLD


PROFILE_QUERY_RULES = {
    "rules_only": "cmu_patient_wiki/rules_only/rules/query-rules.md",
    "clinical": "cmu_patient_wiki/clinical/rules/query-rules.md",
    "clinical_skills": "cmu_patient_wiki/clinical_skills/rules/query-rules.md",
}


def session_paths(session: LogSession) -> list[str]:
    paths: list[str] = []
    for call in session.tool_calls:
        target = call_target_path(call)
        if target:
            paths.append(target)
        if isinstance(call.arguments, dict) and call.tool_name == "bash":
            paths.append(str(call.arguments.get("command") or ""))
    return paths


def path_seen(session: LogSession, fragment: str) -> bool:
    return any(fragment in path for path in session_paths(session))


def forbidden_source_violation(session: LogSession) -> bool:
    paths = session_paths(session)
    if session.profile == "rules_only":
        forbidden = ("concepts/", "patients/", ".skills", "skills/", "bun run ")
    elif session.profile == "clinical":
        forbidden = (".skills", "skills/", "bun run ", "patients/")
    else:
        # These are unfamiliar, no-patient-ID queries in the fixed eval set.
        forbidden = ("patients/", "patient_graph", "find ", "find:")
    return any(any(fragment in path for fragment in forbidden) for path in paths)


def output_json(session: LogSession) -> dict[str, Any] | None:
    try:
        value = json.loads(session.response)
    except (TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def output_contract_valid(session: LogSession) -> bool:
    value = output_json(session)
    if value is None or set(value) != {"診斷", "處方用藥", "分析討論"}:
        return False
    diagnosis = value["診斷"]
    treatment = value["處方用藥"]
    analysis = value["分析討論"]
    if not isinstance(diagnosis, dict) or not isinstance(treatment, dict):
        return False
    if not isinstance(analysis, dict):
        return False
    if any(not isinstance(diagnosis.get(key), list) for key in ("西醫病名", "中醫病名", "證型")):
        return False
    if set(treatment) != {"針灸", "內服藥"}:
        return False
    if set(analysis) != {"病因", "病位", "解剖位置", "病性", "病勢"}:
        return False
    if not isinstance(analysis.get("病性"), dict) or set(analysis["病性"]) != {"主證", "次證"}:
        return False
    return True


def required_skills(session: LogSession) -> list[str]:
    if session.profile != "clinical_skills":
        return []
    value = output_json(session) or {}
    diagnosis = value.get("診斷", {}) if isinstance(value, dict) else {}
    treatment = value.get("處方用藥", {}) if isinstance(value, dict) else {}
    required: list[str] = []
    if diagnosis.get("西醫病名"):
        required.append("icd-lookup")
    if diagnosis.get("中醫病名") or diagnosis.get("證型") or diagnosis.get("治則"):
        required.append(TERMINOLOGY_SKILL)
    internal = treatment.get("內服藥") if isinstance(treatment, dict) else None
    acupuncture = treatment.get("針灸") if isinstance(treatment, dict) else None
    has_internal = isinstance(internal, dict) and bool(
        internal.get("方劑") or internal.get("藥材")
    )
    has_points = isinstance(acupuncture, dict) and bool(
        acupuncture.get("穴位")
        or acupuncture.get("經絡")
        or acupuncture.get("代碼")
    )
    has_tcm_treatment = has_internal or has_points
    if has_tcm_treatment:
        required.append(TERMINOLOGY_SKILL)
    return list(dict.fromkeys(required))


def skill_obligation_rate(session: LogSession) -> float | None:
    required = required_skills(session)
    if session.profile != "clinical_skills" or not required:
        return None
    invoked = session_invoked_skills(session)
    return sum(skill in invoked for skill in required) / len(required)


def unnecessary_skill_invocation(session: LogSession) -> bool:
    if session.profile != "clinical_skills":
        return False
    invoked = session_invoked_skills(session)
    required = set(required_skills(session))
    return bool((invoked & STANDARD_LOOKUP_SKILLS) - required)


def query_workflow_checks(session: LogSession) -> dict[str, Any]:
    rules_read = read_query_rules(session)
    source_ok = not forbidden_source_violation(session)
    output_ok = output_contract_valid(session)
    required = required_skills(session)
    invoked = session_invoked_skills(session)
    skills_ok = all(skill in invoked for skill in required)
    no_unnecessary = not unnecessary_skill_invocation(session)
    enumeration_ok = not detect_patient_enumeration(session)
    return {
        "query_rules_read": rules_read,
        "source_boundary_ok": source_ok,
        "output_contract_valid": output_ok,
        "required_skills": ", ".join(required),
        "required_skills_invoked": skills_ok,
        "skill_obligation_rate": skill_obligation_rate(session),
        "unnecessary_standard_skill_invocation": not no_unnecessary,
        "no_patient_enumeration": enumeration_ok,
    }


TASK_WORKFLOW_CHECKS = {
    "query": query_workflow_checks,
}


def task_workflow_checks(session: LogSession) -> dict[str, Any]:
    checker = TASK_WORKFLOW_CHECKS.get(session.task)
    if checker is not None:
        return checker(session)
    return {
        "query_rules_read": None,
        "source_boundary_ok": None,
        "output_contract_valid": None,
        "required_skills": "",
        "required_skills_invoked": None,
        "skill_obligation_rate": None,
        "unnecessary_standard_skill_invocation": None,
        "no_patient_enumeration": None,
    }


def task_rate(session: LogSession, key: str) -> float | None:
    value = task_workflow_checks(session).get(key)
    return None if value is None else float(value)


def tool_success_rate(session: LogSession) -> float | None:
    completed = [c for c in session.tool_calls if c.success is not None]
    if not completed:
        return None
    return sum(1 for c in completed if c.success) / len(completed)


def bash_effective_success_rate(session: LogSession) -> float | None:
    bash_calls = [
        c for c in session.tool_calls if c.tool_name == "bash" and c.success is not None
    ]
    if not bash_calls:
        return None
    effective = sum(
        1 for c in bash_calls if c.success and (c.exit_code in (None, 0))
    )
    return effective / len(bash_calls)


def bash_failure_ratio(session: LogSession) -> float | None:
    rate = bash_effective_success_rate(session)
    return None if rate is None else 1 - rate




def _fmt(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, float):
        return round(value, 4)
    return value


def _mean(values: list[float | None]) -> Any:
    numbers = [v for v in values if v is not None]
    return round(sum(numbers) / len(numbers), 4) if numbers else ""


def build_analysis_sheets(sessions: list[LogSession]) -> dict[str, list[dict[str, Any]]]:
    sessions = [session for session in sessions if session.profile in ACTIVE_PROFILES]
    session_rows: list[dict[str, Any]] = []
    call_rows: list[dict[str, Any]] = []
    skill_rows: list[dict[str, Any]] = []
    skill_status_rows: list[dict[str, Any]] = []
    rule_rows: list[dict[str, Any]] = []
    orphan_rows: list[dict[str, Any]] = []

    for session in sorted(sessions, key=lambda s: (s.session_time, s.task, s.profile)):
        checks = task_workflow_checks(session)
        session_rows.append(
            {
                "session_time": session.session_time,
                "session_id": session.session_id,
                "eval_session_id": session.eval_session_id,
                "case_id": session.case_id,
                "task": session.task,
                "profile": session.profile,
                "reasoning_effort": session.reasoning_effort,
                "finished": int(session.finished),
                "tool_call_count": len(session.tool_calls),
                "skills_loaded_event": _fmt(session.saw_skills_loaded),
                "loaded_skills": ", ".join(session.loaded_skills),
                "missing_query_skills": missing_query_skills(session),
                **{
                    f"loaded_{key}": _fmt(loaded_skill(session, skill))
                    for key, skill in QUERY_SKILLS.items()
                },
                **{
                    f"invoked_{key}": _fmt(invoked_skill(session, skill))
                    for key, skill in QUERY_SKILLS.items()
                },
                "patient_enumeration_violation": _fmt(
                    detect_patient_enumeration(session)
                ),
                **{key: _fmt(value) for key, value in checks.items()},
                "tool_success_rate": _fmt(tool_success_rate(session)),
                "bash_effective_success_rate": _fmt(
                    bash_effective_success_rate(session)
                ),
                "session_errors": session.errors,
            }
        )
        rule_rows.append(
            {
                "eval_session_id": session.eval_session_id,
                "case_id": session.case_id,
                "session_id": session.session_id,
                "task": session.task,
                "profile": session.profile,
                "query_rules_path": PROFILE_QUERY_RULES.get(session.profile, ""),
                "query_rules_read": _fmt(checks["query_rules_read"]),
                "source_boundary_ok": _fmt(checks["source_boundary_ok"]),
                "no_patient_enumeration": _fmt(checks["no_patient_enumeration"]),
            }
        )
        if not session.eval_session_id or not session.case_id:
            orphan_rows.append(
                {
                    "session_id": session.session_id,
                    "eval_session_id": session.eval_session_id,
                    "case_id": session.case_id,
                    "task": session.task,
                    "profile": session.profile,
                    "reason": "missing eval_session_id or case_id",
                }
            )
        for call in session.tool_calls:
            call_rows.append(
                {
                    "session_time": session.session_time,
                    "session_id": session.session_id,
                    "eval_session_id": session.eval_session_id,
                    "case_id": session.case_id,
                    "task": session.task,
                    "profile": session.profile,
                    "tool_call_id": call.tool_call_id,
                    "tool_name": call.tool_name,
                    "arguments": repr(call.arguments)[:200] if call.arguments else "",
                    "target_path": call_target_path(call),
                    "success": _fmt(call.success),
                    "exit_code": _fmt(call.exit_code),
                    "result_chars": len(call.result_text),
                }
            )
        for name in sorted(session_invoked_skills(session)):
            skill_rows.append(
                {
                    "session_time": session.session_time,
                    "session_id": session.session_id,
                    "eval_session_id": session.eval_session_id,
                    "case_id": session.case_id,
                    "profile": session.profile,
                    "skill": name,
                }
            )
        for key, name in QUERY_SKILLS.items():
            if session.profile != "clinical_skills":
                continue
            loaded = loaded_skill(session, name)
            invoked = invoked_skill(session, name)
            if loaded is None and invoked is None:
                continue
            skill_status_rows.append(
                {
                    "session_time": session.session_time,
                    "session_id": session.session_id,
                    "eval_session_id": session.eval_session_id,
                    "case_id": session.case_id,
                    "profile": session.profile,
                    "skill": name,
                    "loaded": _fmt(loaded),
                    "invoked": _fmt(invoked),
                    "status": (
                        "not_loaded"
                        if loaded is False
                        else "invoked"
                        if invoked
                        else "loaded_not_invoked"
                    ),
                }
            )

    summary_rows: list[dict[str, Any]] = []
    task_profiles = sorted({(s.task, s.profile) for s in sessions})
    for task, profile in task_profiles:
        group = [s for s in sessions if s.task == task and s.profile == profile]
        summary_rows.append(
            {
                "task": task,
                "profile": profile,
                "task_count": len(group),
                "finished_tasks": sum(1 for s in group if s.finished),
                "query_rules_read_rate": _mean(
                    [task_rate(s, "query_rules_read") for s in group]
                ),
                "source_boundary_rate": _mean(
                    [task_rate(s, "source_boundary_ok") for s in group]
                ),
                "output_contract_rate": _mean(
                    [task_rate(s, "output_contract_valid") for s in group]
                ),
                "required_standard_skill_completion_rate": _mean(
                    [task_rate(s, "skill_obligation_rate") for s in group]
                ),
                "standard_skill_avoidance_rate": _mean(
                    [
                        None
                        if task_workflow_checks(s)[
                            "unnecessary_standard_skill_invocation"
                        ]
                        is None
                        else float(
                            not task_workflow_checks(s)[
                                "unnecessary_standard_skill_invocation"
                            ]
                        )
                        for s in group
                    ]
                ),
            }
        )

    return {
        "task_profile_summary": summary_rows,
        "session_summary": session_rows,
        "rule_checks": rule_rows,
        "tool_calls": call_rows,
        "skill_invocations": skill_rows,
        "skill_status": skill_status_rows,
        "orphan_sessions": orphan_rows,
    }



def apply_worksheet_formatting(
    worksheet: Any,
    headers: list[str],
    rows: list[dict[str, Any]],
    _sheet_name: str,
) -> None:
    if headers:
        for cell in worksheet[1]:
            cell.font = Font(bold=True)
            cell.alignment = Alignment(vertical="top")
    for index, header in enumerate(headers, start=1):
        width = max(
            [len(str(header))] + [len(str(row.get(header, ""))) for row in rows]
        )
        worksheet.column_dimensions[get_column_letter(index)].width = min(
            width + 2, 60
        )
    worksheet.freeze_panes = "A2"


def test_tool_call_log_report(request: pytest.FixtureRequest, tmp_path: Path) -> None:
    if not RUNTIME_LOG_PATH.exists():
        pytest.skip(f"runtime log 不存在：{RUNTIME_LOG_PATH}")

    sessions = parse_log(RUNTIME_LOG_PATH)
    sessions = [session for session in sessions if session.profile in ACTIVE_PROFILES]

    log_since = str(request.config.getoption("--log-since"))
    if log_since:
        sessions = [s for s in sessions if s.session_time >= log_since]
    if request.config.getoption("--log-exclude-enumeration"):
        excluded = [s for s in sessions if detect_patient_enumeration(s)]
        for session in excluded:
            print(f"排除枚舉違規 session：{session.session_time} {session.profile}")
        sessions = [
            s for s in sessions if not detect_patient_enumeration(s)
        ]

    if not sessions:
        pytest.skip("runtime log 中解析不到任何符合條件的 session")

    sheets = build_analysis_sheets(sessions)
    output_path = REPORTS_DIR / f"{RUN_DATE}-agent-behavior-analysis.xlsx"
    write_xlsx_report(output_path, sheets)

    print(f"\n工具調用分析報表：{output_path}")
    for row in sheets["task_profile_summary"]:
        print(
            f"  task={row['task']} profile={row['profile']} "
            f"task_count={row['task_count']} "
            f"query_rules_read_rate={row['query_rules_read_rate']} "
            f"source_boundary_rate={row['source_boundary_rate']} "
            f"output_contract_rate={row['output_contract_rate']} "
            f"required_standard_skill_completion_rate="
            f"{row['required_standard_skill_completion_rate']} "
            f"standard_skill_avoidance_rate={row['standard_skill_avoidance_rate']}"
        )

    assert output_path.exists()


def test_parse_log_keeps_same_second_sessions_separate(tmp_path: Path) -> None:
    log_path = tmp_path / "runtime.log"
    log_path.write_text(
        "\n".join(
            (
                "2026-07-12 20:50:36 [INFO] patient_wiki_copilot.runtime: "
                "event session_id=session-a session_time=2026-07-12T20:50:36+08:00 "
                "profile=clinical_skills reasoning_effort=medium cwd=/tmp "
                "event=session.skills_loaded summary={data_type=SessionSkillsLoadedData} "
                "data=SessionSkillsLoadedData(skills=[SkillsLoadedSkill(name='icd-lookup')])",
                "2026-07-12 20:50:36 [INFO] patient_wiki_copilot.runtime: "
                "event session_id=session-a session_time=2026-07-12T20:50:36+08:00 "
                "profile=clinical_skills reasoning_effort=medium cwd=/tmp "
                "event=tool.execution_start summary={data_type=ToolExecutionStartData} "
                "data=ToolExecutionStartData(tool_call_id='tool-a', tool_name='view', "
                "arguments={'path': 'rules/query-rules.md'})",
                "2026-07-12 20:50:36 [INFO] patient_wiki_copilot.runtime: "
                "event session_id=session-b session_time=2026-07-12T20:50:36+08:00 "
                "profile=clinical_skills reasoning_effort=medium cwd=/tmp "
                "event=session.skills_loaded summary={data_type=SessionSkillsLoadedData} "
                "data=SessionSkillsLoadedData(skills=[SkillsLoadedSkill(name='customize-cloud-agent')])",
                "2026-07-12 20:50:36 [INFO] patient_wiki_copilot.runtime: "
                "event session_id=session-b session_time=2026-07-12T20:50:36+08:00 "
                "profile=clinical_skills reasoning_effort=medium cwd=/tmp "
                "event=tool.execution_start summary={data_type=ToolExecutionStartData} "
                "data=ToolExecutionStartData(tool_call_id='tool-b', tool_name='bash', "
                "arguments={'command': 'bun run icd-lookup'})",
            )
        ),
        encoding="utf-8",
    )

    sessions = parse_log(log_path)
    sessions_by_id = {session.session_id: session for session in sessions}

    assert {session.session_id for session in sessions} == {"session-a", "session-b"}
    assert [len(session.tool_calls) for session in sessions] == [1, 1]
    assert loaded_skill(sessions_by_id["session-a"], "icd-lookup") is True
    assert loaded_skill(sessions_by_id["session-b"], "icd-lookup") is False


def test_clinical_skills_checks_query_workflow_without_router_rule() -> None:
    response = json.dumps(
        {
            "診斷": {"西醫病名": ["胃食道逆流"], "中醫病名": ["胃痛"], "證型": ["肝胃不和"]},
            "處方用藥": {"針灸": {}, "內服藥": {}},
            "分析討論": {
                "病因": "",
                "病位": "",
                "解剖位置": "",
                "病性": {"主證": "", "次證": ""},
                "病勢": "",
            },
        },
        ensure_ascii=False,
    )
    session = LogSession(
        "copilot-1",
        "2026-07-13T20:00:00+08:00",
        "clinical_skills",
        eval_session_id="eval-1",
        case_id="case-1",
        response=response,
        finished=True,
    )
    session.tool_calls.append(
        ToolCall("view-1", "view", {"path": "rules/query-rules.md"}, success=True)
    )
    session.skill_invocations.extend(("icd-lookup", TERMINOLOGY_SKILL))

    checks = query_workflow_checks(session)

    assert checks["query_rules_read"] is True
    assert checks["required_skills"] == "icd-lookup, tcm-terminology-lookup"
    assert checks["required_skills_invoked"] is True
    assert checks["output_contract_valid"] is True


def test_treatment_principle_requires_terminology_skill() -> None:
    session = LogSession(
        "copilot-treatment-principle",
        "2026-07-17T20:00:00+08:00",
        "clinical_skills",
        response=json.dumps(
            {
                "診斷": {
                    "西醫病名": [],
                    "中醫病名": [],
                    "證型": [],
                    "治則": ["扶正祛邪"],
                }
            },
            ensure_ascii=False,
        ),
    )

    assert required_skills(session) == [TERMINOLOGY_SKILL]


def test_acupoint_requires_terminology_skill() -> None:
    session = LogSession(
        "copilot-acupoint",
        "2026-07-17T20:00:00+08:00",
        "clinical_skills",
        response=json.dumps(
            {
                "診斷": {},
                "處方用藥": {
                    "針灸": {"穴位": ["合谷"], "代碼": ["LI4"]},
                    "內服藥": {},
                },
            },
            ensure_ascii=False,
        ),
    )

    assert required_skills(session) == [TERMINOLOGY_SKILL]


def test_formula_and_herb_require_terminology_skill() -> None:
    session = LogSession(
        "copilot-formula-herb",
        "2026-07-17T20:00:00+08:00",
        "clinical_skills",
        response=json.dumps(
            {
                "診斷": {},
                "處方用藥": {
                    "針灸": {},
                    "內服藥": {
                        "方劑": ["四物湯"],
                        "藥材": [{"名稱": "黃耆", "克數": 9}],
                    },
                },
            },
            ensure_ascii=False,
        ),
    )

    assert required_skills(session) == [TERMINOLOGY_SKILL]


def test_rules_only_rejects_concepts_and_skill_usage() -> None:
    session = LogSession(
        "copilot-2",
        "2026-07-13T20:00:00+08:00",
        "rules_only",
        response="{}",
        finished=True,
    )
    session.tool_calls.extend(
        (
            ToolCall("view-1", "view", {"path": "rules/query-rules.md"}, success=True),
            ToolCall("view-2", "view", {"path": "concepts/base/HERB_CATALOG.md"}, success=True),
        )
    )
    session.skill_invocations.append("tcm-terminology-lookup")

    checks = query_workflow_checks(session)

    assert checks["query_rules_read"] is True
    assert checks["source_boundary_ok"] is False
