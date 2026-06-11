"""LLM-based semantic matching for Pass 3 reconciliation.

When Pass 1 (exact amount+date+account) and Pass 2 (date tolerance) leave
unmatched items, this module uses LLM to compare counterparty names and summaries
and annotates unmatched items with "suggestions" — potential matches that a human
should review and confirm/reject.

Design: LLM suggestions stay in the unmatched pool. They appear as linked hints
in the review panel. Humans make the final call. This prevents LLM errors from
silently inflating the auto-match rate.
"""

import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from openai import AsyncOpenAI

from config import get_llm_api_key, get_llm_base_url, get_llm_model
from services.matching_service import ReconTransaction

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是一个银行对账专家，专门判断两条交易记录是否代表同一笔交易。

银行流水和总账中的"对方单位名称"可能写法不同但指向同一实体。例如：
- "深圳市腾讯计算机系统有限公司" = "腾讯科技"
- "中国工商银行股份有限公司北京分行" = "工商银行北京分行"
- "ALIBABA (CHINA) TECHNOLOGY CO LTD" = "阿里巴巴"

你需要判断每对候选交易是否是同一笔。判断依据：
1. 收付方名称是否指向同一实体（考虑简称、全称、中英文、笔误）
2. 金额是否接近
3. 日期是否在合理范围内

返回 JSON 格式的建议匹配结果。只返回你确信是同一笔交易的配对，不确定的不要强行匹配。"""

USER_PROMPT_TEMPLATE = """以下是从银行对账中未匹配的交易，请判断哪些可能是同一笔交易。

候选配对（金额在容差范围内，日期在{n}天内）：

{candidate_pairs}

请返回 JSON：
{{"matches": [{{"bank_tx_id": "...", "ledger_tx_id": "...", "confidence": 0.85, "reason": "收付方名称虽不同但指向同一实体：A是B的全称"}}]}}

confidence 标准：
- 0.85-0.95: 非常确信是同一笔交易
- 0.75-0.85: 比较确信
- 0.65-0.75: 有可能，但不确定
- <0.65: 不返回此配对

如果没有发现可匹配的配对，返回 {{"matches": []}}"""


@dataclass
class CandidatePair:
    bank_tx: ReconTransaction
    ledger_tx: ReconTransaction
    amount_diff: Decimal


def _build_candidates(
    bank_txs: list[ReconTransaction],
    ledger_txs: list[ReconTransaction],
    amount_tolerance: Decimal,
    date_tolerance_days: int,
) -> list[CandidatePair]:
    """Build candidate pairs with similar amounts and dates within tolerance."""
    candidates: list[CandidatePair] = []
    for btx in bank_txs:
        for ltx in ledger_txs:
            amount_diff = abs(abs(btx.amount) - abs(ltx.amount))
            if amount_diff > amount_tolerance:
                continue
            date_diff = abs((btx.transaction_date - ltx.transaction_date).days)
            if date_diff > date_tolerance_days:
                continue
            candidates.append(CandidatePair(btx, ltx, amount_diff))
    return candidates


def _format_candidates(
    candidates: list[CandidatePair], date_tolerance_days: int
) -> str:
    """Format candidate pairs for the LLM prompt."""
    lines = []
    for i, cp in enumerate(candidates, 1):
        btx = cp.bank_tx
        ltx = cp.ledger_tx
        date_diff = abs((btx.transaction_date - ltx.transaction_date).days)
        lines.append(
            f"--- 配对 {i} ---\n"
            f"银行流水:\n"
            f"  ID: {btx.id}\n"
            f"  金额: {btx.amount}\n"
            f"  日期: {btx.transaction_date}\n"
            f"  对方单位: {btx.counterparty or '(空)'}\n"
            f"  对方账号: {btx.counterparty_account or '(空)'}\n"
            f"  摘要: {btx.summary or '(空)'}\n"
            f"总账分录:\n"
            f"  ID: {ltx.id}\n"
            f"  金额: {ltx.amount}\n"
            f"  日期: {ltx.transaction_date}\n"
            f"  对方单位: {ltx.counterparty or '(空)'}\n"
            f"  摘要: {ltx.summary or '(空)'}\n"
            f"差异: 金额差{cp.amount_diff}元, 日期差{date_diff}天"
        )
    return "\n".join(lines)


def _parse_llm_response(raw: str) -> list[dict[str, Any]]:
    """Parse LLM JSON response, with error handling."""
    try:
        data = json.loads(raw)
        return data.get("matches", [])
    except json.JSONDecodeError:
        pass

    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if match:
        try:
            data = json.loads(match.group(1))
            return data.get("matches", [])
        except json.JSONDecodeError:
            pass

    logger.warning(f"Failed to parse LLM semantic match response: {raw[:200]}")
    return []


async def annotate_suggestions(
    bank_txs: list[ReconTransaction],
    ledger_txs: list[ReconTransaction],
    amount_tolerance: Decimal = Decimal("0.02"),
    date_tolerance_days: int = 3,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> int:
    """Use LLM to find semantic matches and annotate unmatched items with suggestions.

    Suggestions are written into raw_data of both bank and ledger transactions.
    Items stay in the unmatched pool — humans decide whether to accept.

    Args:
        bank_txs: Unmatched bank transactions after Pass 1 and Pass 2.
        ledger_txs: Unmatched ledger entries after Pass 1 and Pass 2.
        amount_tolerance: Max amount difference for candidate pairs.
        date_tolerance_days: Max date difference for candidate pairs.
        api_key: LLM API key (defaults to settings.llm_api_key).
        base_url: LLM API base URL (defaults to settings.llm_base_url).
        model: LLM model (defaults to settings.llm_model).

    Returns:
        Number of suggested pairs annotated.
    """
    api_key = api_key if api_key is not None else get_llm_api_key()
    base_url = base_url if base_url is not None else get_llm_base_url()
    model = model if model is not None else get_llm_model()

    if not api_key:
        logger.warning("No LLM API key configured, skipping Pass 3")
        return 0

    candidates = _build_candidates(
        bank_txs, ledger_txs, amount_tolerance, date_tolerance_days
    )

    if not candidates:
        logger.info("Pass 3: no candidate pairs to evaluate")
        return 0

    logger.info(
        "Pass 3: evaluating %d candidate pairs via LLM (%d bank × %d ledger)",
        len(candidates), len(bank_txs), len(ledger_txs),
    )

    prompt = USER_PROMPT_TEMPLATE.format(
        n=date_tolerance_days,
        candidate_pairs=_format_candidates(candidates, date_tolerance_days),
    )

    client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    try:
        response = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.1,
            response_format={"type": "json_object"},
        )
    except Exception as e:
        logger.error(f"Pass 3 LLM call failed: {e}")
        return 0

    raw = response.choices[0].message.content or "{}"
    matches_data = _parse_llm_response(raw)

    # Build lookup maps
    bank_map = {tx.id: tx for tx in bank_txs}
    ledger_map = {tx.id: tx for tx in ledger_txs}

    suggestion_count = 0
    for m in matches_data:
        bank_id = m.get("bank_tx_id", "")
        ledger_id = m.get("ledger_tx_id", "")
        confidence = float(m.get("confidence", 0))
        reason = m.get("reason", "")

        if confidence < 0.65:
            continue

        btx = bank_map.get(bank_id)
        ltx = ledger_map.get(ledger_id)
        if not btx or not ltx:
            logger.warning(
                "Pass 3: LLM returned unknown IDs bank=%s ledger=%s",
                bank_id, ledger_id,
            )
            continue

        date_diff = abs((btx.transaction_date - ltx.transaction_date).days)
        amount_diff = abs(abs(btx.amount) - abs(ltx.amount))

        # ── Annotate bank side ──
        suggestion_for_bank = {
            "type": "llm_suggestion",
            "suggested_ledger_tx_id": ltx.id,
            "suggested_ledger_counterparty": ltx.counterparty or "",
            "suggested_ledger_summary": ltx.summary or "",
            "suggested_ledger_date": str(ltx.transaction_date),
            "suggested_ledger_amount": str(ltx.amount),
            "suggested_ledger_voucher_no": ltx.voucher_no or "",
            "confidence": round(confidence, 2),
            "reason": reason,
            "amount_diff": str(amount_diff),
            "date_diff_days": date_diff,
        }
        btx.raw_data["llm_suggestion"] = suggestion_for_bank

        # ── Annotate ledger side ──
        suggestion_for_ledger = {
            "type": "llm_suggestion",
            "suggested_bank_tx_id": btx.id,
            "suggested_bank_counterparty": btx.counterparty or "",
            "suggested_bank_summary": btx.summary or "",
            "suggested_bank_date": str(btx.transaction_date),
            "suggested_bank_amount": str(btx.amount),
            "suggested_bank_serial_no": btx.serial_no or "",
            "suggested_bank_account": btx.counterparty_account or "",
            "confidence": round(confidence, 2),
            "reason": reason,
            "amount_diff": str(amount_diff),
            "date_diff_days": date_diff,
        }
        ltx.raw_data["llm_suggestion"] = suggestion_for_ledger

        suggestion_count += 1
        logger.info(
            "Pass 3 suggestion: bank=%s ⇄ ledger=%s (conf=%.2f, reason=%s)",
            bank_id, ledger_id, confidence, reason[:60],
        )

    logger.info("Pass 3: annotated %d suggestions", suggestion_count)
    return suggestion_count
