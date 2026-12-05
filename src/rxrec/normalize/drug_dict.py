"""通用名 → 医保编码的外置可更新字典（结构校验依医保发〔2019〕55 号附件）。

编码结构（domain/dictionaries/医保编码规则_ICD与药品.md §4 / §5）：

======  ======  ==========================================================
部分     位数    结构
======  ======  ==========================================================
1       1       ``X``（药品识别码，1 位大写字母）
2       5       1 位器官/解剖系统字母 + 2 位药理/治疗学数字 + 2 位化学/药理学字母
3       4       中文通用名拼音首字母（1 位大写字母）+ 名称码（3 位数字）
4-6     13      剂型码 / 规格包装码 / 企业码（原文规则见医保发〔2019〕55 号附件）
======  ======  ==========================================================

本模块只做**结构校验**（位数、字符集、分段），不宣称任何样例码就是官方编码：
包内 CSV 的码字为结构占位样例，落地必须替换为 code.nhsa.gov.cn 在线字典的值。
全量字典外置（``RXREC_DRUG_DICT`` 覆盖默认包内路径），改动文件后自动重载，
避免"改了字典却还用旧映射"。字典缺失或版本过期都显式提示，不静默跳过。
"""

from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from rxrec.engine.errors import RxrecError
from rxrec.rules.engine import normalize_ingredient, strip_dosage_form

#: 外置字典路径环境变量（凭据只走环境变量；本变量是路径，不是凭据）
DRUG_DICT_ENV = "RXREC_DRUG_DICT"
#: 字典允许的最大陈旧天数（超出显式提示更新）
DICT_MAX_AGE_ENV = "RXREC_DRUG_DICT_MAX_AGE_DAYS"
DEFAULT_DICT_MAX_AGE_DAYS = 365

DEFAULT_DICT_PATH = Path(__file__).resolve().parent / "data" / "drug_dict.csv"
REQUIRED_COLUMNS = ("generic_name", "mapped_code", "spec_hint", "version", "as_of")

_CODE_PATTERN = re.compile(r"^X[A-Z]\d{2}[A-Z]{2}[A-Z]\d{3}\d{13}$")


class DrugDictError(RxrecError):
    """字典缺失、结构损坏或版本信息不合法：显式失败，不静默跳过。"""


@dataclass(frozen=True)
class DrugDictRecord:
    """字典一行：通用名 + 医保编码 + 区分依据 + 版本信息。"""

    generic_name: str
    mapped_code: str
    spec_hint: str
    version: str
    as_of: str
    note: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "generic_name": self.generic_name,
            "mapped_code": self.mapped_code,
            "spec_hint": self.spec_hint,
            "version": self.version,
            "as_of": self.as_of,
            "note": self.note,
        }


def validate_medical_insurance_code(code: str) -> list[str]:
    """西药医保 23 位编码的**结构校验**；返回错误清单。

    只校验官方文件明示的 1-10 位结构与总位数/字符集；第 11-23 位按 13 位数字
    校验（原文规则未在本资产中展开，不据此声称编码真实存在）。
    """
    errors: list[str] = []
    value = str(code or "").strip()
    if len(value) != 23:
        errors.append(f"编码应为 23 位，实际 {len(value)} 位")
        return errors
    if value[0] != "X":
        errors.append("第 1 位应为药品识别码 X")
    if not value[1].isalpha() or not value[1].isupper():
        errors.append("第 2 位应为 1 位大写字母（器官/解剖系统）")
    if not value[2:4].isdigit():
        errors.append("第 3-4 位应为 2 位数字（药理/治疗学分类）")
    if not (value[4:6].isalpha() and value[4:6].isupper()):
        errors.append("第 5-6 位应为 2 位大写字母（化学/药理学分类）")
    if not value[6].isalpha() or not value[6].isupper():
        errors.append("第 7 位应为 1 位大写字母（通用名拼音首字母）")
    if not value[7:10].isdigit():
        errors.append("第 8-10 位应为 3 位数字（名称码）")
    if not value[10:].isdigit() or len(value[10:]) != 13:
        errors.append("第 11-23 位应为 13 位数字（剂型/规格包装/企业码）")
    if errors and _CODE_PATTERN.match(value):  # pragma: no cover - 双实现互校
        errors = []
    return errors


def _max_age_days() -> int:
    raw = os.environ.get(DICT_MAX_AGE_ENV, "").strip()
    if not raw:
        return DEFAULT_DICT_MAX_AGE_DAYS
    try:
        value = int(raw)
    except ValueError as exc:
        raise DrugDictError(f"{DICT_MAX_AGE_ENV} 取值非法，须为整数天数") from exc
    if value <= 0:
        raise DrugDictError(f"{DICT_MAX_AGE_ENV} 取值非法，须为正整数天数")
    return value


def _resolve_path(path: str | Path | None) -> Path:
    if path is not None:
        return Path(path).expanduser().resolve()
    override = os.environ.get(DRUG_DICT_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_DICT_PATH.resolve()


def _read_records(path: Path) -> tuple[list[DrugDictRecord], str, str]:
    if not path.is_file():
        raise DrugDictError(
            f"医保编码字典缺失：{path}；请补齐包内 data/drug_dict.csv，或用 {DRUG_DICT_ENV} 指向外置字典",
            hint=f"全量编码在 code.nhsa.gov.cn 动态维护，落地后需按官方字典更新本外置文件",
        )
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            columns = reader.fieldnames or []
            missing = [name for name in REQUIRED_COLUMNS if name not in columns]
            if missing:
                raise DrugDictError(f"医保编码字典缺列：{'、'.join(missing)}（{path}）")
            records: list[DrugDictRecord] = []
            for line_no, row in enumerate(reader, start=2):
                if not any(str(value or "").strip() for value in row.values()):
                    continue
                generic_name = str(row.get("generic_name") or "").strip()
                code = str(row.get("mapped_code") or "").strip()
                if not generic_name:
                    raise DrugDictError(f"医保编码字典第 {line_no} 行缺通用名（{path}）")
                errors = validate_medical_insurance_code(code)
                if errors:
                    raise DrugDictError(
                        f"医保编码字典第 {line_no} 行编码结构非法：{'；'.join(errors)}（{path}）"
                    )
                records.append(
                    DrugDictRecord(
                        generic_name=generic_name,
                        mapped_code=code,
                        spec_hint=str(row.get("spec_hint") or "").strip(),
                        version=str(row.get("version") or "").strip(),
                        as_of=str(row.get("as_of") or "").strip(),
                        note=str(row.get("note") or "").strip(),
                    )
                )
    except UnicodeDecodeError as exc:
        raise DrugDictError(f"医保编码字典非 UTF-8 编码，无法读取（{path}）") from exc
    if not records:
        raise DrugDictError(f"医保编码字典无任何有效行（{path}）")
    version = records[0].version
    as_of = records[0].as_of
    if not version or not as_of:
        raise DrugDictError(f"医保编码字典缺版本或生效日期（{path}）")
    return records, version, as_of


@dataclass
class DrugDict:
    """一次加载的字典快照；同名多编码由 lookup 显式拒绝自动绑定。"""

    records: list[DrugDictRecord]
    path: Path
    version: str
    as_of: str
    unmapped_count: int = 0
    ambiguous_count: int = 0

    @property
    def freshness_warning(self) -> str:
        """版本过期显式提示（按 as_of 与环境变量允许天数比较）。"""
        try:
            as_of_date = date.fromisoformat(self.as_of)
        except ValueError as exc:
            raise DrugDictError(f"医保编码字典 as_of 不是 YYYY-MM-DD：{self.as_of}") from exc
        age = (date.today() - as_of_date).days
        limit = _max_age_days()
        if age > limit:
            return (
                f"字典版本过期：as_of={self.as_of}，距今 {age} 天，超过允许的 {limit} 天；"
                f"请从 code.nhsa.gov.cn 更新外置字典（当前 {self.path}）"
            )
        return ""

    def lookup(self, generic_name: str) -> dict[str, object]:
        """通用名映射；返回 mapped / unmapped / ambiguous / invalid 四态。"""
        name = str(generic_name or "").strip()
        normalized = normalize_ingredient(name) if name else ""
        matches = [rec for rec in self.records if normalize_ingredient(rec.generic_name) == normalized]
        if name and not matches:
            stripped = normalize_ingredient(strip_dosage_form(name))
            matches = [rec for rec in self.records if normalize_ingredient(rec.generic_name) == stripped]

        result: dict[str, object] = {
            "generic_name": name,
            "normalized_name": normalized,
            "mapped_code": "",
            "status": "unmapped",
            "candidate_count": 0,
            "candidates": [],
            "reason": "",
        }
        warning = self.freshness_warning
        if warning:
            result["warning"] = warning  # 版本过期随每次映射显式提示，不静默跳过
        if not name:
            result["reason"] = "通用名为空，无法映射医保编码；落 unmapped 待办"
            self.unmapped_count += 1
            return result
        if not matches:
            result["reason"] = f"字典未收录「{name}」：落 unmapped 待办，需人工补录官方编码，不静默跳过"
            self.unmapped_count += 1
            return result

        distinct = list(dict.fromkeys(rec.mapped_code for rec in matches))
        for code in distinct:
            support = [rec for rec in matches if rec.mapped_code == code]
            result["candidates"].append(  # type: ignore[union-attr]
                {
                    "code": code,
                    "spec_hint": support[0].spec_hint,
                    "distinguish_basis": support[0].spec_hint or support[0].note,
                    "note": support[0].note,
                }
            )
        result["candidate_count"] = len(distinct)

        if len(distinct) > 1:
            self.ambiguous_count += 1
            result["status"] = "ambiguous"
            result["reason"] = (
                f"通用名「{name}」映射到 {len(distinct)} 个医保编码，拒绝自动绑定；"
                "请按 candidates 中的规格/品种区分依据由人工裁定"
            )
            return result

        code = distinct[0]
        errors = validate_medical_insurance_code(code)
        if errors:
            result["status"] = "invalid"
            result["reason"] = f"编码结构校验失败：{'；'.join(errors)}"
            return result
        result["status"] = "mapped"
        result["mapped_code"] = code
        result["reason"] = f"字典命中：{name} → {code}（结构校验通过，官方存在性仍须在线核验）"
        return result

    def reset_counts(self) -> None:
        self.unmapped_count = 0
        self.ambiguous_count = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "version": self.version,
            "as_of": self.as_of,
            "record_count": len(self.records),
            "unmapped_count": self.unmapped_count,
            "ambiguous_count": self.ambiguous_count,
            "freshness_warning": self.freshness_warning,
        }


_CACHE: dict[tuple[str, int, int], DrugDict] = {}


def load_drug_dict(path: str | Path | None = None, *, use_cache: bool = True) -> DrugDict:
    """加载字典；文件变动（mtime/size 变化）自动重载，缺省走包内路径。

    字典缺失或结构损坏抛 ``DrugDictError``——这是显式失败，不返回空字典。
    """
    resolved = _resolve_path(path)
    stat = resolved.stat() if resolved.is_file() else None
    key = (str(resolved), int(stat.st_mtime_ns) if stat else -1, stat.st_size if stat else -1)
    if use_cache and key in _CACHE:
        return _CACHE[key]
    records, version, as_of = _read_records(resolved)
    drug_dict = DrugDict(records=records, path=resolved, version=version, as_of=as_of)
    if use_cache:
        _CACHE.clear()
        _CACHE[key] = drug_dict
    return drug_dict


def lookup(generic_name: str, *, drug_dict: DrugDict | None = None) -> dict[str, object]:
    """模块级便捷映射；未传字典时按默认路径加载。"""
    return (drug_dict or load_drug_dict()).lookup(generic_name)


__all__ = [
    "DRUG_DICT_ENV",
    "DICT_MAX_AGE_ENV",
    "DEFAULT_DICT_PATH",
    "DrugDictError",
    "DrugDictRecord",
    "DrugDict",
    "validate_medical_insurance_code",
    "load_drug_dict",
    "lookup",
]
