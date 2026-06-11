"""LLM-based column mapping — infers CSV column → standard field mapping.

Triggered when the bank config's column_mapping fails to match CSV headers.
Uses OpenAI-compatible API (DeepSeek by default).
"""

import json
import logging
import re
from typing import Any

from openai import AsyncOpenAI

from config import get_llm_api_key, get_llm_base_url, get_llm_model

logger = logging.getLogger(__name__)

# Standard fields we expect in bank statements
STANDARD_FIELDS = {
    "transaction_date": "交易日期/记账日期",
    "posting_date": "起息日/入账日期",
    "serial_no": "交易流水号/凭证号",
    "summary": "摘要/用途/交易说明",
    "amount": "交易金额/发生额",
    "debit_amount": "借方金额/支出金额",
    "credit_amount": "贷方金额/收入金额",
    "balance": "余额/账户余额",
    "counterparty": "对方户名/交易对手",
    "counterparty_account": "对方账号/对方账户",
    "bank_name": "对方行名/对方开户行",
    "currency": "币种/货币",
    "direction": "借贷标志/收支方向",
}

SYSTEM_PROMPT = """你是一个银行流水 CSV 文件的列映射专家。
给定 CSV 文件的表头和前几行数据，推断每列对应的标准字段。

返回一个 JSON 对象，包含：
1. mapping: 标准字段名 → CSV 列名（选择最可能的）
2. confidence: 每个映射的置信度(0.0-1.0)

标准字段说明：
{field_descriptions}

规则：
- 仔细分析表头名称和列内的实际数据值
- 如果表头名称不明确，看数据内容推断（如全是日期格式 → 日期列）
- 只映射你确信的列，不确定的不要映射
- confidence 根据把握程度设定：非常确定 >0.9，比较确定 >0.8，猜测 0.5-0.7
"""

USER_PROMPT_TEMPLATE = """CSV 表头:
{headers}

前 {sample_rows} 行数据:
{sample_data}

请推断每列对应的标准字段，返回 JSON。"""


def _build_field_descriptions() -> str:
    lines = []
    for field, desc in STANDARD_FIELDS.items():
        lines.append(f"  - {field}: {desc}")
    return "\n".join(lines)


def _build_sample_csv(file_path: str, encoding: str, num_rows: int = 5) -> tuple[list[str], list[list[str]]]:
    """Read the first N rows of a CSV file."""
    import csv

    with open(file_path, encoding=encoding, newline="") as f:
        reader = csv.reader(f)
        headers = next(reader)
        rows = []
        for i, row in enumerate(reader):
            if i >= num_rows:
                break
            rows.append(row)
    return headers, rows


async def infer_column_mapping(
    file_path: str,
    file_encoding: str = "UTF-8",
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Use LLM to infer column mapping from a CSV file.

    Args:
        file_path: Path to the CSV file.
        file_encoding: Encoding of the file.
        api_key: LLM API key (defaults to settings.llm_api_key).
        base_url: LLM API base URL (defaults to settings.llm_base_url).
        model: LLM model (defaults to settings.llm_model).

    Returns:
        Dict with keys:
          - mapping: {standard_field: csv_column_name}
          - confidence: {standard_field: float}
          - suggested_encoding: str
          - raw_response: str (for debugging)
    """
    api_key = api_key if api_key is not None else get_llm_api_key()
    base_url = base_url if base_url is not None else get_llm_base_url()
    model = model if model is not None else get_llm_model()

    if not api_key:
        logger.warning("No LLM API key configured, skipping column mapping inference")
        return {"mapping": {}, "confidence": {}, "raw_response": ""}

    headers, sample_rows = _build_sample_csv(file_path, file_encoding)

    client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    try:
        response = await client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT.format(field_descriptions=_build_field_descriptions()),
                },
                {
                    "role": "user",
                    "content": USER_PROMPT_TEMPLATE.format(
                        headers=", ".join(headers),
                        sample_rows=len(sample_rows),
                        sample_data="\n".join(", ".join(row) for row in sample_rows),
                    ),
                },
            ],
            temperature=0.1,
            response_format={"type": "json_object"},
        )
    except Exception as e:
        logger.error(f"LLM call failed: {e}")
        return {"mapping": {}, "confidence": {}, "raw_response": str(e)}

    raw = response.choices[0].message.content or "{}"
    parsed = _parse_llm_response(raw)

    return {
        "mapping": parsed.get("mapping", {}),
        "confidence": parsed.get("confidence", {}),
        "raw_response": raw,
    }


def _parse_llm_response(raw: str) -> dict:
    """Parse LLM JSON response, with error handling."""
    # Try direct JSON parse
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Try extracting JSON from markdown code block
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    logger.warning(f"Failed to parse LLM response as JSON: {raw[:200]}")
    return {}


def needs_human_review(confidence: dict[str, float], threshold: float = 0.8) -> bool:
    """Check if any required field has confidence below threshold."""
    required = {"transaction_date", "amount", "serial_no"}
    for field in required:
        if confidence.get(field, 0) < threshold:
            return True
    return False
