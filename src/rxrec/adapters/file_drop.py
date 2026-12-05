"""C 路取数：外院处方 / 本院医嘱的文件投递。

这是本产品最真实的输入形态——外院导出的格式千差万别：多行表头、合并单元格、
分页分隔行、重复表头、空行脏行、GBK/GB18030 生僻字、超长字段。

三条硬纪律：

1. **行数守恒**：输入的每一行都必须有归属（解析成条目 / 判定为非用药行并留记录），
   对不上就报错——丢行意味着药师少看了一条药。
2. **原文逐字保留**：``raw_text`` 是物理行的原文，不改写、不截断；证据摘录必须是它的子串。
3. **失败即显式**：error 级告警让该文件标为不可用并中止该条链路，不静默丢行。
"""

from __future__ import annotations

import codecs
import csv
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from rxrec.adapters.base import (
    MAX_FIELD_LEN,
    TRUNCATION_MARK,
    AdapterContract,
    BatchParseResult,
    MedicationEntry,
    ParseLevel,
    ParseWarning,
    SourceIndex,
    SourceRef,
    SourceSummary,
)
from rxrec.engine.errors import ParseError, RowConservationError

#: 表头列名 → 统一内部结构的字段（键为去掉空白与括号后的列名）
HEADER_ALIASES: dict[str, str] = {
    "药品编码": "drug_code",
    "医保编码": "drug_code",
    "药物编码": "drug_code",
    "序号": "seq",
    "药品名称": "drug_name",
    "药品": "drug_name",
    "商品名": "drug_name",
    "通用名": "generic_name",
    "药品通用名": "generic_name",
    "规格": "spec",
    "药品规格": "spec",
    "规格含量": "strength",
    "含量": "strength",
    "剂量单位": "dose_unit",
    "单位": "dose_unit",
    "单次剂量": "dose_value",
    "每次剂量": "dose_value",
    "剂量": "dose_value",
    "频次": "freq_code",
    "给药频次": "freq_code",
    "用法频次": "freq_code",
    "疗程": "days",
    "疗程天": "days",
    "给药途径": "route",
    "给药方式": "route",
    "途径": "route",
    "开立时间": "start_date",
    "开始时间": "start_date",
    "医嘱状态": "order_status",
    "状态": "order_status",
    "备注": "note",
    "说明": "note",
}

#: 取数通道代号（与 manifest 的 routes 清单一致）
ROUTE_FILE_DROP = "file_drop"

#: 判定为「分页分隔行」的特征（整行只有一格有值，且文本形如分页标记）
SEPARATOR_PATTERN = re.compile(r"^(第\s*\d+\s*页|打印|分隔|={3,}|-{3,}|—{3,}|~{3,}|\*{3,}|第\d+页共\d+页)")

_DOSE_PATTERN = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*([A-Za-zμµ%]+)?$")
_STRENGTH_PATTERN = re.compile(r"^([0-9]+(?:\.[0-9]+)?\s*[A-Za-zμµ%]+)")


@dataclass(frozen=True)
class InboxMeta:
    """投递目录的元信息（`_inbox_meta.json`）。"""

    patient_ref: str = ""
    batch_ref: str = ""
    files: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, inbox: Path) -> "InboxMeta":
        meta_path = inbox / "_inbox_meta.json"
        if not meta_path.exists():
            return cls()
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ParseError("投递目录元信息不是合法 JSON", source=meta_path.name) from exc
        return cls(
            patient_ref=str(raw.get("patient_ref", "")),
            batch_ref=str(raw.get("batch_ref", "")),
            files={str(k): {str(kk): str(vv) for kk, vv in (v or {}).items()} for k, v in (raw.get("files") or {}).items()},
        )


@dataclass
class PhysicalRow:
    """一行物理行：行号、逐格文本、每格取值的来源行号（合并单元格回填时不同）。

    ``cells`` 是**回填后**的取值（合并单元格的锚点值会填到下面各行）；
    ``physical_cells`` 只放该行物理存在的单元格——``raw_text`` 必须用它，
    否则证据摘录就可能不是原文行的子串。
    """

    line_no: int
    cells: list[str]
    cell_origins: dict[int, int] = field(default_factory=dict)
    physical_cells: list[str] = field(default_factory=list)


def decode_bytes(data: bytes, *, source: str) -> tuple[str, str]:
    """按 UTF-8 / UTF-8-BOM / GB18030 顺序探测编码，返回 (文本, 编码名)。"""
    if data.startswith(codecs.BOM_UTF8):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8", "gb18030"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise ParseError(
        "文件编码无法识别",
        source=source,
        hint="仅支持 UTF-8 / UTF-8-BOM / GBK / GB18030，请让外院另存后重投",
    )


def sniff_delimiter(text: str) -> str:
    """从表头行嗅探分隔符（外院导出常见逗号 / 制表符 / 分号）。"""
    sample = next((line for line in text.splitlines() if line.strip()), "")
    if not sample:
        return ","
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def _stringify(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value).strip()


def _truncate_value(value: str, max_len: int = MAX_FIELD_LEN) -> tuple[str, bool]:
    """超长字段保留首尾并标截断；返回 (新值, 是否截断)。"""
    if len(value) <= max_len:
        return value, False
    head = value[: max_len - len(TRUNCATION_MARK) - 12]
    tail = value[-12:]
    return f"{head}{TRUNCATION_MARK}{tail}", True


def _normalize_header(text: str) -> str:
    return re.sub(r"[\s（）()\[\]【】:：]", "", text)


def _read_xlsx_rows(path: Path) -> list[PhysicalRow]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, data_only=True)
    sheet = workbook.worksheets[0]
    anchors: dict[tuple[int, int], tuple[int, str]] = {}
    for rng in sheet.merged_cells.ranges:
        anchor_value = _stringify(sheet.cell(rng.min_row, rng.min_col).value)
        for row_no in range(rng.min_row, rng.max_row + 1):
            for col_no in range(rng.min_col, rng.max_col + 1):
                if (row_no, col_no) != (rng.min_row, rng.min_col):
                    anchors[(row_no, col_no)] = (rng.min_row, anchor_value)

    rows: list[PhysicalRow] = []
    for row_no, cells in enumerate(sheet.iter_rows(values_only=False), start=1):
        texts: list[str] = []
        physical: list[str] = []
        origins: dict[int, int] = {}
        for col_index, cell in enumerate(cells):
            col_no = col_index + 1
            value = _stringify(cell.value)
            origin = row_no
            if not value and (row_no, col_no) in anchors:
                origin, value = anchors[(row_no, col_no)]
            texts.append(value)
            physical.append(_stringify(cell.value))
            origins[col_index] = origin
        rows.append(
            PhysicalRow(line_no=row_no, cells=texts, cell_origins=origins, physical_cells=physical)
        )
    workbook.close()
    return rows


def _read_csv_rows(path: Path, warnings: list[ParseWarning] | None = None) -> list[PhysicalRow]:
    raw = path.read_bytes()
    try:
        text, _encoding = decode_bytes(raw, source=path.name)
    except ParseError:
        # 整份转码失败：逐行重试，正常的行照常解码，坏行按 latin-1 逐字节保留，
        # 既不丢行也不让坏字节破坏表头识别；同时出 error 级告警让该文件不可用。
        recovered: list[str] = []
        for line in raw.splitlines(keepends=True):
            try:
                decoded, _encoding = decode_bytes(line, source=path.name)
                recovered.append(decoded)
            except ParseError:
                recovered.append(line.decode("latin-1"))
        text = "".join(recovered)
        if warnings is not None:
            warnings.append(
                ParseWarning(
                    level=ParseLevel.ERROR,
                    source=path.name,
                    code="decode_failed",
                    message="文件含无法解码的行，已按字节原样保留供人工核对，不静默丢行",
                )
            )
    delimiter = sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows: list[PhysicalRow] = []
    previous_line = 0
    for record in reader:
        start_line = previous_line + 1
        previous_line = reader.line_num
        cells = [cell.strip() for cell in record]
        rows.append(PhysicalRow(line_no=start_line, cells=cells, physical_cells=list(cells)))
    return rows


def _find_header(rows: list[PhysicalRow]) -> tuple[int, dict[str, tuple[int, str]]]:
    """定位表头行，返回 (表头行下标, 字段 → (列下标, 原始列名))。"""
    for index, row in enumerate(rows):
        mapping: dict[str, tuple[int, str]] = {}
        hits = 0
        for col_no, cell in enumerate(row.cells):
            field_name = HEADER_ALIASES.get(_normalize_header(cell))
            if field_name and field_name not in mapping:
                mapping[field_name] = (col_no, cell)
                hits += 1
        if hits >= 3:
            return index, mapping
    raise ParseError("认不出表头行", source="", hint="表头需至少含药品名称/通用名/规格等 3 个可识别列")


def _is_repeated_header(row: PhysicalRow) -> bool:
    hits = sum(1 for cell in row.cells if _normalize_header(cell) in HEADER_ALIASES)
    return hits >= 3


def _is_separator(row: PhysicalRow) -> bool:
    non_empty = [cell for cell in row.cells if cell]
    if len(non_empty) != 1:
        return False
    return bool(SEPARATOR_PATTERN.match(non_empty[0]))


def _is_dirty_row(row: PhysicalRow, mapping: dict[str, tuple[int, str]]) -> bool:
    """脏行：有内容却完全落不到表头列上（字段数严重不符 / 列错位）。

    空行、分页分隔、重复表头由各自的 noise 判定先行拦下，不算脏行。
    """
    if not [cell for cell in row.cells if cell]:
        return False
    # 字段数严重不符：有效格数不到表头可识别列数的一半（如整行只有一格）
    if len(row.cells) < max(2, len(mapping) // 2):
        return True
    mapped_hits = sum(
        1
        for col_no, _header in mapping.values()
        if col_no < len(row.cells) and row.cells[col_no]
    )
    return mapped_hits == 0


def _extract_org_code_from_header(rows: list[PhysicalRow], header_index: int) -> str:
    """从表头区找「机构编码」并取同一行右侧的第一个非空格。"""
    for row in rows[:header_index]:
        for col_no, cell in enumerate(row.cells):
            if "机构编码" in cell:
                for follower in row.cells[col_no + 1 :]:
                    if follower:
                        return follower.strip()
    return ""


def _build_entry(
    row: PhysicalRow,
    mapping: dict[str, tuple[int, str]],
    *,
    source_file: str,
    source_org_code: str,
    source_type: str,
    warnings: list[ParseWarning],
) -> tuple[MedicationEntry, dict[str, int]]:
    """把一行物理行变成一条 MedicationEntry，并记录每个字段实际所在的物理行号。"""

    def cell_of(field_name: str) -> tuple[str, int]:
        hit = mapping.get(field_name)
        if not hit:
            return "", row.line_no
        col_no, _header = hit
        if col_no >= len(row.cells):
            return "", row.line_no
        value = row.cells[col_no].strip()
        origin = row.cell_origins.get(col_no, row.line_no)
        return value, origin

    origins: dict[str, int] = {}

    def take(field_name: str) -> str:
        value, origin = cell_of(field_name)
        if value:
            origins[field_name] = origin
        return value

    drug_code = take("drug_code")
    drug_name = take("drug_name")
    generic_name = take("generic_name")
    spec = take("spec")
    strength_explicit = take("strength")
    dose_raw = take("dose_value")
    dose_unit_explicit = take("dose_unit")
    freq_code = take("freq_code")
    route = take("route")
    days_raw = take("days")
    start_date = take("start_date")
    take("note")
    take("order_status")

    truncated_fields: list[str] = []
    for field_name, value in (
        ("drug_name", drug_name),
        ("generic_name", generic_name),
        ("spec", spec),
        ("route", route),
    ):
        shortened, truncated = _truncate_value(value)
        if truncated:
            truncated_fields.append(field_name)
            if field_name == "drug_name":
                drug_name = shortened
            elif field_name == "generic_name":
                generic_name = shortened
            elif field_name == "spec":
                spec = shortened
            else:
                route = shortened
    if truncated_fields:
        warnings.append(
            ParseWarning(
                level=ParseLevel.INFO,
                source=source_file,
                code="field_truncated",
                message=f"字段超长已截断（原文保留在 raw_text）：{'、'.join(truncated_fields)}",
                line_no=row.line_no,
            )
        )

    dose_value, dose_unit = dose_raw, dose_unit_explicit
    if dose_raw:
        matched = _DOSE_PATTERN.match(dose_raw.replace(" ", ""))
        if matched:
            dose_value = matched.group(1)
            if not dose_unit:
                dose_unit = matched.group(2) or ""
        else:
            warnings.append(
                ParseWarning(
                    level=ParseLevel.INFO,
                    source=source_file,
                    code="dose_unparsed",
                    message="剂量表述未按「数值+单位」拆解，原样保留待归一层处理",
                    line_no=row.line_no,
                )
            )

    strength = strength_explicit
    if not strength:
        spec_matched = _STRENGTH_PATTERN.match(spec.replace(" ", ""))
        if spec_matched:
            strength = spec_matched.group(1)

    days = ""
    if days_raw:
        days = str(int(float(days_raw))) if re.fullmatch(r"[0-9]+(\.[0-9]+)?", days_raw) else days_raw

    raw_text = " | ".join(cell for cell in row.physical_cells if cell)
    entry = MedicationEntry(
        drug_code=drug_code,  # 文件自带编码时取用；样例不自带则留空，不伪造
        drug_name=drug_name,
        generic_name=generic_name,
        spec=spec,
        strength=strength,
        dose_value=dose_value,
        dose_unit=dose_unit,
        freq_code=freq_code.lower(),
        route=route,
        start_date=start_date,
        days=days,
        source_org_code=source_org_code,
        source_type=source_type,
        raw_text=raw_text,
        source_ref=SourceRef(file=source_file, line_no=row.line_no),
    )
    return entry, origins


class FileDropAdapter(AdapterContract):
    """投递目录适配器：扫描目录里的 xlsx / csv，产出统一的 MedicationEntry。"""

    def __init__(self, inbox: Path, meta: InboxMeta | None = None) -> None:
        self.inbox = Path(inbox)
        self.meta = meta if meta is not None else InboxMeta.load(self.inbox)
        #: (文件名, 行号) → 字段来源行号；解析单个文件时写入，供批次装配时取用
        self._last_origins: dict[tuple[str, int], dict[str, int]] = {}

    def _candidate_files(self) -> list[Path]:
        if not self.inbox.exists():
            raise ParseError("投递目录不存在", source=str(self.inbox))
        files = [
            path
            for path in sorted(self.inbox.iterdir())
            if path.is_file()
            and path.suffix.lower() in {".xlsx", ".csv"}
            and not path.name.startswith("_")
        ]
        return files

    def fetch(self) -> BatchParseResult:
        """扫描投递目录，返回条目、告警与来源摘要。"""
        result = BatchParseResult()
        for path in self._candidate_files():
            entries, warnings, summary, lines = self._parse_file(path, result.unmapped_fields)
            result.entries.extend(entries)
            result.warnings.extend(warnings)
            result.sources.append(summary)
            for line_no, text in lines.items():
                result.index.add(path.name, line_no, text)
            base = len(result.entries) - len(entries)
            for offset, entry in enumerate(entries):
                result.entry_field_origins[base + offset] = self._last_origins.get(
                    (path.name, entry.source_ref.line_no), {}
                )
        return result

    def _parse_file(
        self, path: Path, unmapped_fields: list[str] | None = None
    ) -> tuple[list[MedicationEntry], list[ParseWarning], SourceSummary, dict[int, str]]:
        warnings: list[ParseWarning] = []
        rows = (
            _read_xlsx_rows(path)
            if path.suffix.lower() == ".xlsx"
            else _read_csv_rows(path, warnings)
        )
        header_index, mapping = _find_header(rows)

        # 表头里出现统一结构不认识的列：留痕并出 warning，不丢字段（原文仍在 raw_text）
        if unmapped_fields is not None:
            for cell in rows[header_index].cells:
                normalized = _normalize_header(cell)
                if cell and normalized not in HEADER_ALIASES and cell not in unmapped_fields:
                    unmapped_fields.append(cell)
                    warnings.append(
                        ParseWarning(
                            level=ParseLevel.INFO,
                            source=path.name,
                            code="unmapped_header_field",
                            message=f"表头列 {cell} 未纳入统一结构，原文字段已保留",
                            line_no=rows[header_index].line_no,
                        )
                    )

        meta_entry = self.meta.files.get(path.name, {})
        org_code = _extract_org_code_from_header(rows, header_index) or meta_entry.get("source_org_code", "")
        org_name = meta_entry.get("source_org_name", "")
        source_type = meta_entry.get("source_type", "")
        if not org_code:
            org_code = "UNKNOWN_ORG"
            warnings.append(
                ParseWarning(
                    level=ParseLevel.WARNING,
                    source=path.name,
                    code="org_code_missing",
                    message="未能确定机构编码，该文件来源标为 UNKNOWN_ORG",
                )
            )
        if not source_type:
            source_type = "local_order_file" if org_code == "LOCAL" else "external_rx_file"

        entries: list[MedicationEntry] = []
        noise_rows = 0
        data_rows = rows[header_index + 1 :]
        for row in data_rows:
            non_empty = [cell for cell in row.cells if cell]
            if not non_empty:
                noise_rows += 1
                warnings.append(
                    ParseWarning(
                        level=ParseLevel.INFO,
                        source=path.name,
                        code="blank_row",
                        message="空行（不计丢行）",
                        line_no=row.line_no,
                    )
                )
                continue
            if _is_repeated_header(row):
                noise_rows += 1
                warnings.append(
                    ParseWarning(
                        level=ParseLevel.WARNING,
                        source=path.name,
                        code="repeated_header",
                        message="分页重复表头行（不计丢行）",
                        line_no=row.line_no,
                    )
                )
                continue
            if _is_separator(row):
                noise_rows += 1
                warnings.append(
                    ParseWarning(
                        level=ParseLevel.WARNING,
                        source=path.name,
                        code="page_separator",
                        message="分页分隔行（不计丢行）",
                        line_no=row.line_no,
                    )
                )
                continue
            if _is_dirty_row(row, mapping):
                # 字段数严重不符：error 级，文件标不可用，但该行仍计入守恒不丢
                noise_rows += 1
                warnings.append(
                    ParseWarning(
                        level=ParseLevel.ERROR,
                        source=path.name,
                        code="row_malformed",
                        message="脏行：有内容但字段数与表头严重不符，无法归属",
                        line_no=row.line_no,
                    )
                )
                continue

            entry, origins = _build_entry(
                row,
                mapping,
                source_file=path.name,
                source_org_code=org_code,
                source_type=source_type,
                warnings=warnings,
            )
            if not entry.drug_name and not entry.generic_name:
                noise_rows += 1
                warnings.append(
                    ParseWarning(
                        level=ParseLevel.ERROR,
                        source=path.name,
                        code="row_unusable",
                        message="该行既无药品名称也无通用名，无法归属",
                        line_no=row.line_no,
                    )
                )
                continue
            self._last_origins[(path.name, row.line_no)] = origins
            entries.append(entry)

        physical_rows = len(data_rows)
        parsed_rows = len(entries)
        if parsed_rows + noise_rows != physical_rows:
            raise RowConservationError(
                f"行数守恒失败：物理行 {physical_rows} 行，解析 {parsed_rows} 行，非用药行 {noise_rows} 行",
                source=path.name,
                hint="有行未被归属，已中止该文件以免药师少看一条药",
            )

        has_error = any(w.level is ParseLevel.ERROR for w in warnings)
        summary = SourceSummary(
            source=path.name,
            source_org_code=org_code,
            source_org_name=org_name,
            source_type=source_type,
            route=ROUTE_FILE_DROP,
            physical_rows=physical_rows,
            parsed_rows=parsed_rows,
            noise_rows=noise_rows,
            usable=not has_error,
            note="" if not has_error else "存在 error 级解析告警，该来源标为不可用",
        )
        lines = {row.line_no: " | ".join(cell for cell in row.physical_cells if cell) for row in data_rows}
        return entries, warnings, summary, lines


__all__ = [
    "ROUTE_FILE_DROP",
    "FileDropAdapter",
    "InboxMeta",
    "PhysicalRow",
    "decode_bytes",
    "sniff_delimiter",
    "MAX_FIELD_LEN",
    "TRUNCATION_MARK",
]
