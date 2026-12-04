"""咨询登记领域服务：受理客服咨询，自动触发意图预测，启动全链路处理。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class InquiryService(BaseModuleService):
    MODULE = "inquiry"
    ENTITY = "咨询记录"
    OPERATION_TERM = "登记咨询"
    ACTION_HOLD = None
    LIST_FIELDS = ["用户编号", "咨询内容", "咨询渠道", "登记时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["用户编号", "咨询内容", "咨询渠道"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记咨询": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """重写 create_entry，将登记动作放在 edit 上下文内，将跨模块预测放在上下文外。"""
        with store.edit(self.MODULE):
            entry, missing = self._create_entry_core(values)
        if entry and not missing:
            self._auto_predict(entry)
        return entry, missing

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        return self._create_entry_core(values)

    def _create_entry_core(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f) or "").strip()]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["登记时间"] = entry.get("登记时间") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        entry["登记编号"] = entry.get("登记编号") or f"INQU-{entry['id']:04d}"
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def _auto_predict(self, inquiry: dict[str, Any]) -> None:
        """登记咨询后自动进行意图预测。在 edit 上下文外调用，可以安全修改其他模块。"""
        from app.services.intent_predict import IntentPredictService
        from app.services import contract_v2 as cv2
        text = inquiry.get("咨询内容", "")
        if not text:
            return
        predictor = IntentPredictService()
        result = predictor.predict_intent(text)
        pred_text = result.get("预测分类", "未分类")
        pred_score = result.get("置信度分数", 0)
        needs_review = result.get("需人工复核", False)
        inquiry_ref = inquiry.get("登记编号")

        # 创建意图预测记录（同时写入 V1 原表格字段与 V2 契约身份字段）
        with store.edit("intent_predict"):
            pred_rows = store.rows("intent_predict")
            pred_id = max((int(row.get("id", 0)) for row in pred_rows), default=0) + 1
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            decision_id = cv2.decision_id_for(pred_id)
            pred_rows.append({
                "id": pred_id,
                "原始咨询": text,
                "预测分类": str(pred_text),
                "置信度分数": str(pred_score),
                "预测时间": now,
                "登记编号": f"INTE-{pred_id:04d}",
                "负责人": inquiry.get("负责人", ""),
                "生效版本": "v2.0",
                "备注说明": f"自动触发预测 咨询{inquiry_ref}"
                + (" | 需人工复核" if needs_review else ""),
                "status": "草稿",
                "pending": True,
                "abnormal": needs_review,
                # V2 契约字段：独立主题、可比较数值分数、独立复核状态、判定身份
                "contract_version": "v2",
                "decision_id": decision_id,
                "inquiry_ref": inquiry_ref,
                "topic": cv2.parse_topic(pred_text),
                "score": cv2.parse_score(pred_score),
                "review_state": cv2.REVIEW_PENDING_MANUAL if needs_review else cv2.REVIEW_NOT_REQUIRED,
                "provenance": cv2.PROVENANCE_REAL,
                "source_generation": 1,
            })

        # 低置信度自动创建人工复核记录
        if needs_review:
            with store.edit("human_review"):
                review_rows = store.rows("human_review")
                rev_id = max((int(row.get("id", 0)) for row in review_rows), default=0) + 1
                review_ref = f"HUMA-{rev_id:04d}"
                review_rows.append({
                    "id": rev_id,
                    "原预测分类": str(pred_text),
                    "人工判定": "",
                    "修正原因": "低置信度自动转复核",
                    "复核人": "",
                    "登记编号": review_ref,
                    "负责人": inquiry.get("负责人", ""),
                    "生效版本": "v2.0",
                    "备注说明": f"咨询{inquiry_ref}预测置信度不足，需人工复核",
                    "status": "草稿",
                    "pending": True,
                    "abnormal": False,
                    # V2 契约字段：复核待办直接绑定实际发出的判定身份
                    "contract_version": "v2",
                    "review_ref": review_ref,
                    "decision_id": decision_id,
                    "inquiry_ref": inquiry_ref,
                    "review_state": cv2.REVIEW_PENDING_MANUAL,
                    "provenance": cv2.PROVENANCE_REAL,
                })