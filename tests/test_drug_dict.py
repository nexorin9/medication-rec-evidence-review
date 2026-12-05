"""外置医保编码字典：命中、未命中、同名多编码拒绝、字典缺失显式提示。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from rxrec.normalize.drug_dict import (
    DEFAULT_DICT_PATH,
    DRUG_DICT_ENV,
    DrugDictError,
    load_drug_dict,
    validate_medical_insurance_code,
)


def test_dictionary_hit_and_23_digit_structure() -> None:
    dictionary = load_drug_dict()
    result = dictionary.lookup("阿莫西林")
    assert result["status"] == "mapped"
    assert result["candidate_count"] == 1
    code = result["mapped_code"]
    assert len(code) == 23
    assert code.startswith("X")
    assert validate_medical_insurance_code(code) == []
    for record in dictionary.records:
        assert len(record.mapped_code) == 23
        assert validate_medical_insurance_code(record.mapped_code) == []


def test_unmapped_name_is_counted_with_explicit_reason() -> None:
    dictionary = load_drug_dict()
    dictionary.reset_counts()
    result = dictionary.lookup("并不存在的通用名")
    assert result["status"] == "unmapped"
    assert result["candidate_count"] == 0
    assert result["mapped_code"] == ""
    assert "unmapped" in str(result["reason"])
    assert dictionary.unmapped_count == 1


def test_ambiguous_name_refuses_auto_binding() -> None:
    dictionary = load_drug_dict()
    result = dictionary.lookup("胰岛素")
    assert result["status"] == "ambiguous"
    assert result["mapped_code"] == ""
    assert result["candidate_count"] >= 2
    assert "拒绝自动绑定" in str(result["reason"])
    candidates = result["candidates"]
    assert isinstance(candidates, list)
    assert all(item["distinguish_basis"] for item in candidates)


def test_missing_dictionary_file_raises_explicit_error() -> None:
    with pytest.raises(DrugDictError, match="字典缺失"):
        load_drug_dict("/definitely/not/exists/drug_dict.csv")


def test_environment_override_loads_external_dictionary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    external = tmp_path / "external_dict.csv"
    shutil.copyfile(DEFAULT_DICT_PATH, external)
    monkeypatch.setenv(DRUG_DICT_ENV, str(external))
    dictionary = load_drug_dict()
    assert dictionary.path == external.resolve()
    assert dictionary.lookup("二甲双胍")["status"] == "mapped"


def test_structure_validation_rejects_bad_codes() -> None:
    assert validate_medical_insurance_code("XJ01ABC0013010201001200") == []
    assert any("23 位" in error for error in validate_medical_insurance_code("XJ01ABC"))
    assert any("识别码 X" in error for error in validate_medical_insurance_code("Y" + "J01ABC0013010201001200"))


def test_freshness_info_is_exposed_not_silently_skipped() -> None:
    dictionary = load_drug_dict()
    health = dictionary.as_dict()
    assert health["version"]
    assert health["as_of"]
    assert "freshness_warning" in health
