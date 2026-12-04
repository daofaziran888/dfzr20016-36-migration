"""V2 预测契约 HTTP 接口。

与 V1 资源路由（``/api/intent_predict``、``/api/human_review``）并存：
- V1 端点原封不动继续返回中文字段 + 字符串置信度，旧页面可继续登记和复核；
- V2 端点返回独立主题/数值分数/复核状态字段，并携带判定身份与迁移凭据。

路径全部以 ``/api/contract/v2`` 开头，避免与 ``/api/{module}`` 动态路由冲突。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services import contract_v2 as cv2
from app.services.human_review import HumanReviewService
from app.services.intent_predict import IntentPredictService
from app.store import store

router = APIRouter(prefix="/api/contract/v2", tags=["预测契约V2"])


class ReviewConfirmPayload(BaseModel):
    review_ref: str = Field(..., description="旧页面打开的人工复核记录编号，幂等键")
    selected_topic: str | None = Field(default=None, description="坐席最终选择的主题")
    reviewer: str | None = None
    reason: str | None = None
    migration_token: str | None = Field(default=None, description="预测契约迁移凭据，可空")


class ReestimatePayload(BaseModel):
    inquiry_ref: str


class TakeoverPayload(BaseModel):
    review_ref: str = Field(..., description="旧页面正在办理的人工复核记录编号")


def _ensure_backfilled() -> None:
    cv2.backfill_legacy_rows()


@router.get("/predictions")
def list_prediction_contracts(inquiry_ref: str | None = None) -> dict[str, Any]:
    """预测契约列表：新页面读取独立字段与判定身份。"""
    _ensure_backfilled()
    rows = store.rows(cv2.PREDICTION_MODULE)
    if inquiry_ref:
        rows = [row for row in rows if cv2.inquiry_ref_of(row) == inquiry_ref]
    items = [cv2.build_prediction_contract(row) for row in rows]
    return {"contract_version": "v2", "total": len(items), "items": items}


@router.get("/predictions/{decision_id}")
def get_prediction_contract(decision_id: str) -> dict[str, Any]:
    """按判定身份回查某次实际发出的判断。"""
    _ensure_backfilled()
    row = cv2.find_prediction_by_decision(decision_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"判定身份 {decision_id} 不存在")
    return cv2.build_prediction_contract(row)


@router.post("/reviews/confirm")
def confirm_review(payload: ReviewConfirmPayload) -> dict[str, Any]:
    """幂等确认复核。

    新旧两种客户端经同一复核记录编号补发同一次提交复核时最多完成一次：
    已受理的记录返回首次回执并保留当时所选判断，绝不第二次落库。
    """
    _ensure_backfilled()
    review = cv2.find_review_by_ref(payload.review_ref)
    if review is None:
        raise HTTPException(status_code=404, detail=f"复核记录 {payload.review_ref} 不存在")

    # 出示迁移凭据时先核验，凭据不匹配拒绝确认，防止跨判断误确认。
    expected_token = cv2.migration_token(payload.review_ref)
    if payload.migration_token is not None and payload.migration_token != expected_token:
        raise HTTPException(status_code=409, detail="迁移凭据与复核记录编号不匹配，拒绝确认")

    service = HumanReviewService()
    # 必须在编辑事务内取活动记录，事务外读到的是独立 JSON 副本，改了不会落库。
    with store.edit(cv2.REVIEW_MODULE):
        review = cv2.find_review_by_ref(payload.review_ref)
        if review is None:
            raise HTTPException(status_code=404, detail=f"复核记录 {payload.review_ref} 不存在")
        entry, message, confirmed_now = service.confirm_review(
            review,
            selected_topic=payload.selected_topic,
            reviewer=payload.reviewer,
            reason=payload.reason,
            client_contract="v2",
        )
    # 仅首次确认且发生修正时回流一次，与 V1 动作接口保持一致。
    if confirmed_now and entry.get("人工判定") != entry.get("原预测分类"):
        service._feedback_to_label_training(entry)
    receipt = cv2.build_review_receipt(entry)
    receipt["message"] = message
    receipt["idempotency_key"] = cv2.idempotency_key(payload.review_ref)
    return {"ok": True, **receipt}


@router.get("/reviews/{review_ref}")
def get_review_contract(review_ref: str) -> dict[str, Any]:
    """按复核记录编号回查复核回执（含已确认的真实旧判断）。"""
    _ensure_backfilled()
    review = cv2.find_review_by_ref(review_ref)
    if review is None:
        raise HTTPException(status_code=404, detail=f"复核记录 {review_ref} 不存在")
    return cv2.build_review_receipt(review)


@router.post("/migration-credential")
def issue_migration_credential(payload: TakeoverPayload) -> dict[str, Any]:
    """新版本部署后为旧页面持有的复核记录编号补发预测契约迁移凭据。

    凭据对同一编号恒定，重复申请拿到同一枚；同时回传该编号指向的旧判断，
    缺少真实预测归属的历史记录明确标记待核对。
    """
    _ensure_backfilled()
    review = cv2.find_review_by_ref(payload.review_ref)
    if review is None:
        raise HTTPException(status_code=404, detail=f"复核记录 {payload.review_ref} 不存在")

    linked_prediction = None
    if review.get("decision_id"):
        linked_prediction = cv2.find_prediction_by_decision(str(review["decision_id"]))
    return {
        "contract_version": "v2",
        "review_ref": payload.review_ref,
        "migration_token": cv2.migration_token(payload.review_ref),
        "idempotency_key": cv2.idempotency_key(payload.review_ref),
        "decision_id": review.get("decision_id"),
        "provenance": review.get("provenance", cv2.REVIEW_NEEDS_RECONCILIATION),
        "review_state": review.get("review_state"),
        "legacy_prediction": cv2.build_prediction_contract(linked_prediction) if linked_prediction else None,
        "review_receipt": cv2.build_review_receipt(review),
    }


@router.post("/inquiries/{inquiry_ref}/reestimate")
def reestimate(inquiry_ref: str, payload: ReestimatePayload) -> dict[str, Any]:
    """新页面为同一咨询申请一次重估。

    每个咨询至多受理一次重估；重估产生独立的新一代预测和一条强制人工核对
    待办，不覆盖任何已存在的旧判断。
    """
    _ensure_backfilled()
    if payload.inquiry_ref != inquiry_ref:
        raise HTTPException(status_code=422, detail="路径与请求体的咨询编号不一致")

    inquiry = next(
        (row for row in store.rows(cv2.INQUIRY_MODULE) if row.get("登记编号") == inquiry_ref),
        None,
    )
    if inquiry is None:
        raise HTTPException(status_code=404, detail=f"咨询 {inquiry_ref} 不存在")

    existing = cv2.predictions_for_inquiry(inquiry_ref)
    generations = [int(row.get("source_generation", 1) or 1) for row in existing]
    if any(gen > 1 for gen in generations):
        raise HTTPException(status_code=409, detail=f"咨询 {inquiry_ref} 已受理过重估，同一咨询仅可重估一次")

    result = IntentPredictService().predict_intent(inquiry.get("咨询内容", ""))
    next_generation = (max(generations) if generations else 1) + 1
    prediction = cv2.create_generation_prediction(inquiry, result, generation=next_generation)
    todo = cv2.create_reestimate_review(inquiry, prediction)

    with store.edit(cv2.INQUIRY_MODULE):
        active_inquiry = next(
            (row for row in store.rows(cv2.INQUIRY_MODULE) if row.get("登记编号") == inquiry_ref),
            None,
        )
        if active_inquiry is not None:
            active_inquiry["reestimate_decision_id"] = prediction["decision_id"]
            active_inquiry["reestimate_review_ref"] = todo["review_ref"]
            active_inquiry["reestimate_status"] = "待核对"

    return {
        "ok": True,
        "message": f"咨询 {inquiry_ref} 重估已受理，已生成第 {next_generation} 代判断与人工核对待办",
        "prediction": cv2.build_prediction_contract(prediction),
        "review_todo": cv2.build_review_receipt(todo),
    }


@router.post("/inquiries/{inquiry_ref}/takeover")
def takeover(inquiry_ref: str, payload: TakeoverPayload) -> dict[str, Any]:
    """V2 接手入口：坐席持迁移凭据从旧页面接手办理。

    返回明确的办理指引：
    - 旧确认尚未写入且重估待办仍在等待 → 等重估核对后另办；
    - 旧确认已经实际写入 → 继续已有办理（沿用已确认的旧结果）。
    """
    _ensure_backfilled()
    review = cv2.find_review_by_ref(payload.review_ref)
    if review is None:
        raise HTTPException(status_code=404, detail=f"复核记录 {payload.review_ref} 不存在")

    # 迁移凭据由编号确定性生成，接手时一并回传给坐席核对。
    migration_token = cv2.migration_token(payload.review_ref)
    old_confirmed = review.get("status") == "已确认"

    inquiry = next(
        (row for row in store.rows(cv2.INQUIRY_MODULE) if row.get("登记编号") == inquiry_ref),
        None,
    )
    reestimate_ref = inquiry.get("reestimate_review_ref") if inquiry else None
    reestimate_todo = cv2.find_review_by_ref(reestimate_ref) if reestimate_ref else None
    waiting_reestimate = bool(reestimate_todo and reestimate_todo.get("status") != "已确认")

    if old_confirmed:
        guidance = "continue_existing"
        guidance_text = "旧确认已实际写入，继续已有办理：沿用已确认的旧判断结果"
    elif waiting_reestimate:
        guidance = "await_reestimate_reconciliation"
        guidance_text = "旧确认尚未返回且重估待办仍在等待，等重估核对后另办"
    else:
        guidance = "continue_existing"
        guidance_text = "尚无重估待办，继续已有办理"

    with store.edit(cv2.INQUIRY_MODULE):
        active_inquiry = next(
            (row for row in store.rows(cv2.INQUIRY_MODULE) if row.get("登记编号") == inquiry_ref),
            None,
        )
        if active_inquiry is not None:
            active_inquiry["legacy_takeover_decision_id"] = review.get("decision_id")
            active_inquiry["legacy_takeover_review_ref"] = payload.review_ref
            active_inquiry["legacy_result_applied"] = bool(old_confirmed)

    return {
        "ok": True,
        "contract_version": "v2",
        "inquiry_ref": inquiry_ref,
        "migration_token": migration_token,
        "guidance": guidance,
        "guidance_text": guidance_text,
        "legacy_confirmation_written": old_confirmed,
        "legacy_result_applied": bool(old_confirmed),
        "waiting_reestimate": waiting_reestimate,
        "review_receipt": cv2.build_review_receipt(review),
    }


@router.get("/inquiries/{inquiry_ref}")
def inquiry_contract_detail(inquiry_ref: str) -> dict[str, Any]:
    """新咨询详情：指出是否已用旧结果接手，以及重估产生了什么待办。"""
    _ensure_backfilled()
    inquiry = next(
        (row for row in store.rows(cv2.INQUIRY_MODULE) if row.get("登记编号") == inquiry_ref),
        None,
    )
    if inquiry is None:
        raise HTTPException(status_code=404, detail=f"咨询 {inquiry_ref} 不存在")

    predictions = [
        cv2.build_prediction_contract(row)
        for row in cv2.predictions_for_inquiry(inquiry_ref)
    ]
    reviews = [cv2.build_review_receipt(row) for row in cv2.reviews_for_inquiry(inquiry_ref)]

    reestimate_ref = inquiry.get("reestimate_review_ref")
    reestimate_todo = cv2.find_review_by_ref(reestimate_ref) if reestimate_ref else None
    reestimate_decision = (
        cv2.find_prediction_by_decision(str(inquiry["reestimate_decision_id"]))
        if inquiry.get("reestimate_decision_id") else None
    )

    legacy_ref = inquiry.get("legacy_takeover_review_ref")
    legacy_review = cv2.find_review_by_ref(legacy_ref) if legacy_ref else None

    return {
        "contract_version": "v2",
        "inquiry_ref": inquiry_ref,
        "inquiry": {
            "登记编号": inquiry.get("登记编号"),
            "咨询内容": inquiry.get("咨询内容"),
            "负责人": inquiry.get("负责人"),
            "status": inquiry.get("status"),
        },
        "predictions": predictions,
        "reviews": reviews,
        "legacy_takeover": {
            "review_ref": legacy_ref,
            "decision_id": inquiry.get("legacy_takeover_decision_id"),
            "legacy_result_applied": bool(inquiry.get("legacy_result_applied")),
            "confirmed_review": cv2.build_review_receipt(legacy_review) if legacy_review else None,
        },
        "reestimate": {
            "requested": reestimate_ref is not None,
            "status": inquiry.get("reestimate_status"),
            "decision_id": inquiry.get("reestimate_decision_id"),
            "prediction": cv2.build_prediction_contract(reestimate_decision) if reestimate_decision else None,
            "todo": cv2.build_review_receipt(reestimate_todo) if reestimate_todo else None,
        },
    }
