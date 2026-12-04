"""V2 预测契约领域逻辑。

V1（旧契约）把主题、置信度、待复核状态揉在中文字段里：
``预测分类`` 携带 ``(低置信度)`` 后缀、``置信度分数`` 是字符串、是否待复核只能
从 ``abnormal``/备注里猜。V2 契约把它们拆成独立字段，并为每次实际发出的判断
分配稳定的判定身份 ``decision_id``，让复核、迁移凭据和重估都能指向具体判断。

本模块只负责契约装配、历史数据回填和幂等键，HTTP 编排在
``app/routers/contract_v2.py``。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from datetime import datetime, timezone
from typing import Any

from app.store import store

# 新旧页面共享的两个业务模块，V1 资源路由继续读写原表格。
PREDICTION_MODULE = "intent_predict"
REVIEW_MODULE = "human_review"
INQUIRY_MODULE = "inquiry"

# V2 复核状态枚举（独立字段，不再靠中文后缀推断）。
REVIEW_PENDING_MANUAL = "pending_manual"        # 等待人工复核
REVIEW_CONFIRMED = "confirmed"                  # 已确认
REVIEW_NOT_REQUIRED = "auto_accepted"           # 置信度足够，无需复核
REVIEW_NEEDS_RECONCILIATION = "needs_reconciliation"  # 历史记录缺少真实预测归属

# 预测归属：真实判断 vs 待核对历史记录。
PROVENANCE_REAL = "real"
PROVENANCE_RECONCILE = "needs_reconciliation"

LOW_CONFIDENCE_SUFFIX = "(低置信度)"
# 备注里自动预测的咨询引用，例如「自动触发预测 咨询INQU-0007」。
_INQUIRY_REF_RE = re.compile(r"咨询(INQU-\d+)")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")


def decision_id_for(prediction_id: int) -> str:
    """每条预测记录对应一个稳定判定身份。"""
    return f"DEC-{prediction_id:04d}"


def parse_topic(raw_category: Any) -> str | None:
    """从旧格式 ``预测分类`` 提取纯主题，剥离低置信度后缀。"""
    if raw_category is None:
        return None
    text = str(raw_category).strip()
    if not text:
        return None
    return text.removesuffix(LOW_CONFIDENCE_SUFFIX).strip() or None


def parse_score(raw_score: Any) -> float:
    """旧契约置信度是字符串，V2 契约返回可比较数值，无法解析按 0.0 处理。"""
    if isinstance(raw_score, (int, float)):
        return round(float(raw_score), 4)
    try:
        return round(float(str(raw_score).strip()), 4)
    except (ValueError, TypeError):
        return 0.0


def _review_state_for(prediction: dict[str, Any]) -> str:
    explicit = prediction.get("review_state")
    if explicit:
        return str(explicit)
    if prediction.get("abnormal") or LOW_CONFIDENCE_SUFFIX in str(prediction.get("预测分类", "")):
        return REVIEW_PENDING_MANUAL
    return REVIEW_NOT_REQUIRED


def inquiry_ref_of(prediction: dict[str, Any]) -> str | None:
    """读取预测实际指向的咨询编号；优先独立字段，回退到备注解析。"""
    ref = prediction.get("inquiry_ref")
    if ref:
        return str(ref)
    match = _INQUIRY_REF_RE.search(str(prediction.get("备注说明", "")))
    return match.group(1) if match else None


def backfill_legacy_rows() -> None:
    """幂等回填历史记录的 V2 身份字段。

    新版本部署后第一次访问 V2 接口时运行：
    - 每条预测补 ``decision_id``/数值分数/纯主题/独立复核状态；
    - 能解析出咨询归属的标记为真实判断，否则明确标记 ``待核对``；
    - 复核记录回填它当时指向的判定身份，保留 V1 已确认的人工判定。
    """
    with store.edit(PREDICTION_MODULE):
        for row in store.rows(PREDICTION_MODULE):
            row.setdefault("decision_id", decision_id_for(int(row["id"])))
            row.setdefault("topic", parse_topic(row.get("预测分类")))
            row.setdefault("score", parse_score(row.get("置信度分数")))
            row.setdefault("review_state", _review_state_for(row))
            row.setdefault("contract_version", "v1")
            if inquiry_ref_of(row):
                row.setdefault("provenance", PROVENANCE_REAL)
            else:
                # 缺少真实预测归属的历史记录：归属与独立复核状态都明确标记待核对。
                row["provenance"] = REVIEW_NEEDS_RECONCILIATION
                row["review_state"] = REVIEW_NEEDS_RECONCILIATION

    with store.edit(REVIEW_MODULE):
        for row in store.rows(REVIEW_MODULE):
            row.setdefault("review_ref", str(row.get("登记编号", f"HUMA-{int(row['id']):04d}")))
            row.setdefault("contract_version", "v1")
            if not row.get("decision_id"):
                linked = _find_prediction_for_review(row)
                if linked is not None:
                    row["decision_id"] = linked["decision_id"]
                    row["provenance"] = PROVENANCE_REAL
                else:
                    row["provenance"] = REVIEW_NEEDS_RECONCILIATION
            row.setdefault("provenance", PROVENANCE_REAL if row.get("decision_id") else REVIEW_NEEDS_RECONCILIATION)
            if not row.get("review_state"):
                if row.get("status") == "已确认":
                    row["review_state"] = REVIEW_CONFIRMED
                elif row.get("provenance") == REVIEW_NEEDS_RECONCILIATION:
                    row["review_state"] = REVIEW_NEEDS_RECONCILIATION
                else:
                    row["review_state"] = REVIEW_PENDING_MANUAL


def _find_prediction_for_review(review: dict[str, Any]) -> dict[str, Any] | None:
    """按原预测分类在同一咨询的预测里定位复核记录指向的真实判断。"""
    topic = parse_topic(review.get("原预测分类"))
    inquiry_ref = None
    match = _INQUIRY_REF_RE.search(str(review.get("备注说明", "")))
    if match:
        inquiry_ref = match.group(1)
    candidates = [
        row for row in store.rows(PREDICTION_MODULE)
        if parse_topic(row.get("预测分类")) == topic
        and (inquiry_ref is None or inquiry_ref_of(row) == inquiry_ref)
    ]
    return candidates[0] if candidates else None


def build_prediction_contract(prediction: dict[str, Any]) -> dict[str, Any]:
    """把表格记录装配成 V2 预测契约（独立字段 + 判定身份）。"""
    return {
        "contract_version": "v2",
        "prediction_id": int(prediction["id"]),
        "decision_id": str(prediction.get("decision_id") or decision_id_for(int(prediction["id"]))),
        "inquiry_ref": inquiry_ref_of(prediction),
        "topic": parse_topic(prediction.get("预测分类")),
        "score": parse_score(prediction.get("score", prediction.get("置信度分数"))),
        "review_state": str(prediction.get("review_state") or _review_state_for(prediction)),
        "provenance": str(prediction.get("provenance") or PROVENANCE_REAL),
        "raw_category": prediction.get("预测分类"),
        "confidence_text": str(prediction.get("置信度分数", "")),
        "predicted_at": prediction.get("预测时间"),
        "source_generation": int(prediction.get("source_generation", 1) or 1),
        "record_status": prediction.get("status"),
        "登记编号": prediction.get("登记编号"),
        "备注说明": prediction.get("备注说明"),
    }


def build_review_receipt(review: dict[str, Any]) -> dict[str, Any]:
    """V2 复核回执：以复核记录编号为幂等键，指向它实际确认的判定身份。"""
    return {
        "contract_version": "v2",
        "review_id": int(review["id"]),
        "review_ref": str(review.get("review_ref") or review.get("登记编号")),
        "decision_id": review.get("decision_id"),
        "topic": parse_topic(review.get("人工判定") or review.get("原预测分类")),
        "selected_topic": parse_topic(review.get("人工判定")) or parse_topic(review.get("原预测分类")),
        "review_state": str(review.get("review_state") or REVIEW_PENDING_MANUAL),
        "provenance": str(review.get("provenance") or REVIEW_NEEDS_RECONCILIATION),
        "confirmed": review.get("status") == "已确认",
        "reviewer": review.get("复核人"),
        "record_status": review.get("status"),
        "登记编号": review.get("登记编号"),
    }


def idempotency_key(review_ref: str) -> str:
    """同一复核记录编号的重复提交共享幂等键，保证最多完成一次。"""
    return f"review-confirm:{review_ref.strip()}"


def migration_token(review_ref: str) -> str:
    """预测契约迁移凭据：对复核记录编号做带密钥的确定性签名。

    坐席从 V2 接手入口出示该凭据即可定位旧页面正在办理的复核与旧判断，
    重复申请始终拿到同一枚凭据。
    """
    secret = os.environ.get("WORKBENCH_CONTRACT_SECRET", "workbench-contract-v2").encode()
    digest = hmac.new(secret, review_ref.strip().encode(), hashlib.sha256).hexdigest()
    return f"PMC-{digest[:24]}"


def find_review_by_ref(review_ref: str) -> dict[str, Any] | None:
    ref = review_ref.strip()
    return next(
        (row for row in store.rows(REVIEW_MODULE)
         if str(row.get("review_ref") or row.get("登记编号")) == ref),
        None,
    )


def find_prediction_by_decision(decision_id: str) -> dict[str, Any] | None:
    return next(
        (row for row in store.rows(PREDICTION_MODULE)
         if str(row.get("decision_id")) == decision_id),
        None,
    )


def predictions_for_inquiry(inquiry_ref: str) -> list[dict[str, Any]]:
    return [
        row for row in store.rows(PREDICTION_MODULE)
        if inquiry_ref_of(row) == inquiry_ref
    ]


def reviews_for_inquiry(inquiry_ref: str) -> list[dict[str, Any]]:
    refs = {row["decision_id"] for row in predictions_for_inquiry(inquiry_ref) if row.get("decision_id")}

    def _mentions_inquiry(row: dict[str, Any]) -> bool:
        match = _INQUIRY_REF_RE.search(str(row.get("备注说明", "")))
        return bool(match and match.group(1) == inquiry_ref)

    return [
        row for row in store.rows(REVIEW_MODULE)
        if row.get("inquiry_ref") == inquiry_ref
        or row.get("decision_id") in refs
        or _mentions_inquiry(row)
    ]


def create_generation_prediction(inquiry: dict[str, Any], result: dict[str, Any], *, generation: int) -> dict[str, Any]:
    """落一条新一代预测（重估），与旧判断各自独立、互不覆盖。"""
    with store.edit(PREDICTION_MODULE):
        rows = store.rows(PREDICTION_MODULE)
        pred_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        needs_review = bool(result.get("需人工复核", False))
        entry = {
            "id": pred_id,
            "原始咨询": inquiry.get("咨询内容", ""),
            "预测分类": str(result.get("预测分类")),
            "置信度分数": str(result.get("置信度分数", 0)),
            "预测时间": _now(),
            "登记编号": f"INTE-{pred_id:04d}",
            "负责人": inquiry.get("负责人", ""),
            "生效版本": "v2.0",
            "备注说明": f"V2重估 咨询{inquiry.get('登记编号')} 第{generation}代判断",
            "status": "草稿",
            "pending": True,
            "abnormal": needs_review,
            "contract_version": "v2",
            "decision_id": decision_id_for(pred_id),
            "inquiry_ref": inquiry.get("登记编号"),
            "topic": parse_topic(result.get("预测分类")),
            "score": parse_score(result.get("置信度分数", 0)),
            "review_state": REVIEW_PENDING_MANUAL if needs_review else REVIEW_NOT_REQUIRED,
            "provenance": PROVENANCE_REAL,
            "source_generation": generation,
        }
        rows.append(entry)
        return dict(entry)


def create_reestimate_review(inquiry: dict[str, Any], prediction: dict[str, Any]) -> dict[str, Any]:
    """重估强制产生一条待人工核对的待办，绑定新判定身份。"""
    with store.edit(REVIEW_MODULE):
        rows = store.rows(REVIEW_MODULE)
        rev_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        entry = {
            "id": rev_id,
            "原预测分类": str(prediction.get("预测分类")),
            "人工判定": "",
            "修正原因": "V2重估待核对",
            "复核人": "",
            "登记编号": f"HUMA-{rev_id:04d}",
            "负责人": inquiry.get("负责人", ""),
            "生效版本": "v2.0",
            "备注说明": f"重估核对待办 咨询{inquiry.get('登记编号')} 判定{prediction['decision_id']}",
            "status": "草稿",
            "pending": True,
            "abnormal": True,
            "contract_version": "v2",
            "review_ref": f"HUMA-{rev_id:04d}",
            "decision_id": prediction["decision_id"],
            "inquiry_ref": inquiry.get("登记编号"),
            "review_state": REVIEW_PENDING_MANUAL,
            "provenance": PROVENANCE_REAL,
        }
        rows.append(entry)
        return dict(entry)
