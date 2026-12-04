"""人工复核领域服务：低置信度预测转人工判定，修正结果回流到分类反馈训练。

契约迁移要点：
- ``提交复核`` 以复核记录编号为幂等键，新旧两种客户端经同一编号补发同一次
  提交复核最多完成一次，重复提交原样返回首次回执；
- 复核记录绑定它实际确认的 ``decision_id``，接口切换期间到达的旧确认只会落回
  旧判断，不会覆盖 V2 刚生成的重估预测；
- V1 已受理（已确认）的记录保留当时所选人工判定，后续动作不再改写判断。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services import contract_v2 as cv2
from app.store import store


class HumanReviewService(BaseModuleService):
    MODULE = "human_review"
    ENTITY = "复核记录"
    OPERATION_TERM = "提交复核"
    ACTION_HOLD = None
    LIST_FIELDS = ["原预测分类", "人工判定", "修正原因", "复核人", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["原预测分类", "人工判定", "修正原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交复核": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """重写 run_action，将本模块修改与跨模块反馈分开。"""
        with store.edit(self.MODULE):
            entry, msg, confirmed_now = self._run_action_core(entry_id, action)
        # 仅在首次确认且发生修正时回流；幂等重放 confirmed_now=False，不会重复回流。
        if entry and action == "提交复核" and confirmed_now \
                and entry.get("人工判定") != entry.get("原预测分类"):
            self._feedback_to_label_training(entry)
        return entry, msg

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str, bool]:
        return self._run_action_core(entry_id, action)

    def _run_action_core(
        self, entry_id: int, action: str,
    ) -> tuple[dict[str, Any] | None, str, bool]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在", False
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不在可执行范围内", False

        if action == "提交复核":
            return self.confirm_review(entry)

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}", False

    def confirm_review(
        self,
        entry: dict[str, Any],
        *,
        selected_topic: str | None = None,
        reviewer: str | None = None,
        reason: str | None = None,
        client_contract: str = "v1",
    ) -> tuple[dict[str, Any], str, bool]:
        """幂等确认复核。V1 动作与 V2 确认接口共用本方法。

        返回值第三项 ``confirmed_now`` 表示本次调用是否真正完成了首次确认：
        已确认记录直接回传首次回执（保留当时所选判断），不做第二次写入，
        该项为 ``False``；待确认/草稿记录才执行状态流转并固化判定身份。
        """
        review_ref = str(entry.get("review_ref") or entry.get("登记编号") or f"HUMA-{int(entry['id']):04d}")
        entry.setdefault("review_ref", review_ref)

        if entry.get("status") == "已确认":
            # 幂等重放：V1 复核已受理时保留当时所选判断，任何字段都不再改写。
            entry.setdefault("review_state", cv2.REVIEW_CONFIRMED)
            return entry, f"{self.ENTITY}已提交复核（编号 {review_ref} 此前已受理，返回首次回执）", False

        if selected_topic is not None and str(selected_topic).strip():
            entry["人工判定"] = str(selected_topic).strip()
        if reviewer is not None and str(reviewer).strip():
            entry["复核人"] = str(reviewer).strip()
        if reason is not None and str(reason).strip():
            entry["修正原因"] = str(reason).strip()

        corrected = entry.get("人工判定") != entry.get("原预测分类")
        entry["abnormal"] = bool(corrected)
        entry["复核人"] = entry.get("复核人") or entry.get("负责人", "系统")
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["review_state"] = cv2.REVIEW_CONFIRMED
        entry.setdefault("contract_version", client_contract)
        entry.setdefault(
            "provenance",
            cv2.PROVENANCE_REAL if entry.get("decision_id") else cv2.REVIEW_NEEDS_RECONCILIATION,
        )
        # 旧页面在切换期间提交的确认可能没有带判定身份：按原预测分类补链，
        # 仍找不到真实预测归属时明确标记待核对，绝不挂到新重估判断上。
        if not entry.get("decision_id"):
            linked = self._link_decision(entry)
            entry["decision_id"] = linked["decision_id"] if linked else None
            entry["provenance"] = cv2.PROVENANCE_REAL if linked else cv2.REVIEW_NEEDS_RECONCILIATION
        return entry, f"{self.ENTITY}已提交复核（受理编号 {review_ref}）", True

    def _link_decision(self, review: dict[str, Any]) -> dict[str, Any] | None:
        topic = cv2.parse_topic(review.get("原预测分类"))
        inquiry_ref = None
        for row in store.rows(cv2.PREDICTION_MODULE):
            if cv2.parse_topic(row.get("预测分类")) == topic and cv2.inquiry_ref_of(row):
                inquiry_ref = cv2.inquiry_ref_of(row)
                break
        candidates = [
            row for row in store.rows(cv2.PREDICTION_MODULE)
            if cv2.parse_topic(row.get("预测分类")) == topic
            and (inquiry_ref is None or cv2.inquiry_ref_of(row) == inquiry_ref)
        ]
        if not candidates:
            return None
        # 显式选最早一代判断：旧确认绝不绑定重估产生的新预测。
        return min(candidates, key=lambda row: (int(row.get("source_generation", 1) or 1), int(row["id"])))

    def _feedback_to_label_training(self, review: dict[str, Any]) -> None:
        """复核修正结果回流到标注工具（在 edit 上下文外）。"""
        with store.edit("label_tool"):
            label_rows = store.rows("label_tool")
            label_id = max((int(row.get("id", 0)) for row in label_rows), default=0) + 1
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            label_rows.append({
                "id": label_id,
                "原始文本": review.get("修正原因", ""),
                "标注类别": review.get("人工判定", ""),
                "标注人员": review.get("复核人", "系统反馈"),
                "标注日期": now,
                "登记编号": f"LABE-{label_id:04d}",
                "负责人": review.get("负责人", ""),
                "生效版本": review.get("生效版本", "v1.0"),
                "备注说明": f"来源：复核修正 HUMA-{review['id']:04d}",
                "status": "草稿",
                "pending": True,
                "abnormal": False,
            })
