import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from eval_item_normalization import normalize_item, split_compound_items
import pytest


pytestmark = pytest.mark.unit


def test_removes_english_parenthetical_from_external_rag_diagnosis() -> None:
    assert normalize_item("過敏性鼻炎（Allergic rhinitis, unspecified）") == "過敏性鼻炎"
    assert normalize_item("帕金森氏症（Parkinson's disease）") == "帕金森氏"


def test_does_not_split_comma_inside_english_parenthetical() -> None:
    assert split_compound_items("過敏性鼻炎（Allergic rhinitis, unspecified）") == [
        "過敏性鼻炎（Allergic rhinitis, unspecified）"
    ]


def test_maps_guillain_barre_english_and_chinese_names() -> None:
    assert normalize_item("Guillain-Barre syndrome") == "格林巴雷證候群"
    assert normalize_item("格林巴雷症候群") == "格林巴雷證候群"


def test_diagnosis_canonical_names_are_supported() -> None:
    assert normalize_item("格林巴雷症候群") == normalize_item("Guillain-Barre syndrome")
    assert normalize_item("胃食道逆流性疾病") == normalize_item("胃食道逆流")
    assert normalize_item("recurrent Rt cerebellum tonsil glioma") == normalize_item("腦瘤")
    assert normalize_item("high grade") == ""


def test_tcm_historical_sleep_and_reflux_synonyms_are_normalized() -> None:
    for synonym in ("目不瞑", "不得眠", "不得臥", "不寐", "無眠", "不眠", "少睡", "少寐", "不睡"):
        assert normalize_item(synonym) == "失眠"
    for synonym in ("吞酸", "噫酸", "咽酸"):
        assert normalize_item(synonym) == "胃食道逆流"


def test_removes_nested_english_parenthetical_without_removing_chinese_parenthetical() -> None:
    assert (
        normalize_item("第四期慢性腎臟疾病(重度)（Chronic kidney disease, stage 4 (severe)）")
        == "第四期慢性腎臟病"
    )
    assert normalize_item("新冠肺炎後遺證（長新冠）") == "長新冠"


def test_keeps_standalone_english_synonym_support() -> None:
    assert split_compound_items("Bell's palsy") == ["Bell's palsy"]
    assert normalize_item("Bell's palsy") == "顏面神經麻痹"
