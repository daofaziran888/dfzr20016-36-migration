"""V2 预测契约迁移测试。

覆盖叙事中的关键场景：
- V1/V2 双格式并存，各自指向同一条实际发出的判断；
- 切换期间旧确认缺少判定身份时只落回旧预测，不冲突新重估判断；
- 同一复核记录编号补发提交复核最多完成一次（幂等、保留首次所选判断）；
- 缺少真实预测归属的历史记录明确标记待核对；
- 同一咨询仅可重估一次，重估产生独立待办；
- V2 接手入口区分继续已有办理 / 等重估核对后另办；
- 咨询详情指出是否已用旧结果接手及重估待办。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def isolated_store():
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        db_path = tf.name
    os.environ["WORKBENCH_DB"] = db_path
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]
    yield
    for name in (db_path, os.path.join(os.path.dirname(db_path), "triage.sqlite3")):
        try:
            os.unlink(name)
        except OSError:
            pass


def _seed_row(module: str, **fields):
    from app.store import store
    with store.edit(module):
        rows = store.rows(module)
        nid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry = {"id": nid, "pending": False, "abnormal": False}
        entry.update(fields)
        rows.append(entry)
    return nid


def _force_low_confidence_setup():
    """构造必然转人工复核的低置信度环境。"""
    _seed_row("category", 类别名称="播放体验", 关键词集="播放,视频", 启用状态="已启用",
              status="已确认", 优先级="1", 登记编号="C01", 负责人="t",
              生效版本="v1", 备注说明="")
    _seed_row("keyword_lib", 关键词="视频播放", 所属类别="播放体验", status="已确认",
              匹配权重="1.0", 登记编号="K01", 添加日期="2026-11-29",
              负责人="t", 生效版本="v1", 备注说明="")
    _seed_row("threshold", 参数名称="min_confidence", 当前阈值="0.80", status="已确认",
              生效时间="2026-11-29", 调整原因="test", 登记编号="T01",
              负责人="t", 生效版本="v1", 备注说明="")
    _seed_row("threshold", 参数名称="confidence_margin", 当前阈值="0.50", status="已确认",
              生效时间="2026-11-29", 调整原因="test", 登记编号="T02",
              负责人="t", 生效版本="v1", 备注说明="")


def _client() -> TestClient:
    from app.main import app
    return TestClient(app)


def _create_low_confidence_inquiry():
    """登记一条必然产生待复核预测和复核待办的咨询，返回 (咨询编号, 预测, 复核)。"""
    from app.services.inquiry import InquiryService
    from app.store import store
    entry, missing = InquiryService().create_entry({
        "用户编号": "USR-001", "咨询内容": "今天心情不好怎么办",
        "咨询渠道": "在线客服", "负责人": "测试员",
    })
    assert not missing
    inquiry_ref = entry["登记编号"]
    prediction = [r for r in store.rows("intent_predict") if r.get("inquiry_ref") == inquiry_ref][0]
    review = [r for r in store.rows("human_review") if r.get("inquiry_ref") == inquiry_ref][0]
    return inquiry_ref, prediction, review


class TestDualContractCoexistence:

    def test_v1_keeps_legacy_string_fields(self):
        _force_low_confidence_setup()
        _create_low_confidence_inquiry()
        client = _client()
        resp = client.get("/api/intent_predict")
        assert resp.status_code == 200
        items = resp.json()["items"]
        mine = [r for r in items if r.get("inquiry_ref")]
        assert mine, "新预测应出现在 V1 列表"
        row = mine[0]
        # 旧页面继续读到原表格字段与字符串置信度
        assert isinstance(row["置信度分数"], str)
        assert "(低置信度)" in row["预测分类"]
        assert "预测分类" in row and "原始咨询" in row

    def test_v2_returns_independent_fields_and_decision_identity(self):
        _force_low_confidence_setup()
        inquiry_ref, prediction, review = _create_low_confidence_inquiry()
        client = _client()
        resp = client.get(f"/api/contract/v2/predictions?inquiry_ref={inquiry_ref}")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["contract_version"] == "v2"
        contract = payload["items"][0]
        # 独立字段：纯主题、可比较数值、独立复核状态
        assert contract["topic"] == "播放体验"
        assert isinstance(contract["score"], float)
        assert contract["review_state"] == "pending_manual"
        assert contract["decision_id"] == prediction["decision_id"]
        assert contract["provenance"] == "real"
        assert contract["source_generation"] == 1

    def test_two_contracts_point_to_same_real_judgment(self):
        _force_low_confidence_setup()
        inquiry_ref, prediction, _ = _create_low_confidence_inquiry()
        client = _client()
        v2 = client.get(f"/api/contract/v2/predictions?inquiry_ref={inquiry_ref}").json()["items"][0]
        # V2 判定身份能直接回查，且与 V1 表格记录是同一条
        detail = client.get(f"/api/contract/v2/predictions/{v2['decision_id']}").json()
        assert detail["prediction_id"] == prediction["id"]
        assert detail["raw_category"] == prediction["预测分类"]


class TestLegacyBackfill:

    def test_seed_history_without_real_attribution_is_flagged(self):
        client = _client()
        resp = client.get("/api/contract/v2/predictions")
        contracts = resp.json()["items"]
        # 种子数据没有咨询归属，必须明确待核对
        seed_contracts = [c for c in contracts if c["provenance"] == "needs_reconciliation"]
        assert seed_contracts
        for contract in seed_contracts:
            assert contract["inquiry_ref"] is None
            assert contract["review_state"] == "needs_reconciliation"

    def test_backfill_is_idempotent(self):
        from app.services import contract_v2 as cv2
        client = _client()
        client.get("/api/contract/v2/predictions")
        from app.store import store
        first = {r["id"]: r["decision_id"] for r in store.rows("intent_predict")}
        cv2.backfill_legacy_rows()
        second = {r["id"]: r["decision_id"] for r in store.rows("intent_predict")}
        assert first == second

    def test_legacy_review_without_real_attribution_is_flagged(self):
        """种子复核记录无法定位真实预测，确认后仍明确标记待核对。"""
        client = _client()
        client.get("/api/contract/v2/predictions")  # 触发回填
        from app.store import store
        legacy_review = next(r for r in store.rows("human_review") if not r.get("decision_id"))
        review_ref = legacy_review["登记编号"]

        receipt = client.post("/api/contract/v2/reviews/confirm", json={
            "review_ref": review_ref,
            "selected_topic": "账户登录",
        }).json()
        assert receipt["provenance"] == "needs_reconciliation"
        assert receipt["decision_id"] is None
        confirmed = store.find("human_review", legacy_review["id"])
        assert confirmed["provenance"] == "needs_reconciliation"
        assert confirmed["review_state"] == "confirmed"


class TestMigrationCredential:

    def test_credential_is_deterministic_and_carries_legacy_judgment(self):
        _force_low_confidence_setup()
        inquiry_ref, prediction, review = _create_low_confidence_inquiry()
        client = _client()
        url = "/api/contract/v2/migration-credential"
        body = {"review_ref": review["登记编号"]}
        first = client.post(url, json=body).json()
        second = client.post(url, json=body).json()
        assert first["migration_token"] == second["migration_token"]
        assert first["migration_token"].startswith("PMC-")
        assert first["decision_id"] == prediction["decision_id"]
        assert first["provenance"] == "real"
        assert first["legacy_prediction"]["decision_id"] == prediction["decision_id"]

    def test_credential_unknown_review_404(self):
        client = _client()
        resp = client.post("/api/contract/v2/migration-credential", json={"review_ref": "HUMA-9999"})
        assert resp.status_code == 404


class TestSwitchTimeConflictAndIdempotency:

    def test_late_legacy_confirm_binds_old_prediction_not_reestimate(self):
        _force_low_confidence_setup()
        inquiry_ref, gen1, review = _create_low_confidence_inquiry()
        client = _client()

        # 新客户端先重估，产生第二代判断与新待办
        re = client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/reestimate",
                         json={"inquiry_ref": inquiry_ref, "operator": "新坐席"})
        assert re.status_code == 200
        gen2 = re.json()["prediction"]
        new_todo = re.json()["review_todo"]
        assert gen2["decision_id"] != gen1["decision_id"]
        assert gen2["source_generation"] == 2

        # 模拟旧格式：旧确认请求缺少新版本的判定身份
        from app.store import store
        with store.edit("human_review"):
            review_row = store.find("human_review", review["id"])
            review_row.pop("decision_id", None)

        # 旧确认经 V1 动作接口到达（无判定身份字段）
        v1_resp = client.post(f"/api/human_review/{review['id']}/actions",
                              json={"action": "提交复核"})
        assert v1_resp.status_code == 200
        assert v1_resp.json()["ok"] is True

        confirmed = store.find("human_review", review["id"])
        # 旧确认只落回第一代旧判断，没有挂到刚生成的重估预测上
        assert confirmed["decision_id"] == gen1["decision_id"]
        assert confirmed["decision_id"] != gen2["decision_id"]
        assert confirmed["status"] == "已确认"

        # 重估待办仍是独立的待核对状态，未被旧确认波及
        todo_row = next(r for r in store.rows("human_review")
                        if r["review_ref"] == new_todo["review_ref"])
        assert todo_row["status"] == "草稿"
        assert todo_row["decision_id"] == gen2["decision_id"]

    def test_duplicate_confirm_completes_at_most_once_and_keeps_selection(self):
        _force_low_confidence_setup()
        inquiry_ref, _, review = _create_low_confidence_inquiry()
        client = _client()
        from app.store import store

        # 第一次确认（新客户端，带迁移凭据）
        cred = client.post("/api/contract/v2/migration-credential",
                           json={"review_ref": review["登记编号"]}).json()
        first = client.post("/api/contract/v2/reviews/confirm", json={
            "review_ref": review["登记编号"],
            "selected_topic": "账户登录",
            "reviewer": "坐席甲",
            "reason": "用户实际是登录问题",
            "migration_token": cred["migration_token"],
        })
        assert first.status_code == 200
        assert first.json()["review_state"] == "confirmed"
        assert first.json()["selected_topic"] == "账户登录"

        labels_after_first = len(store.rows("label_tool"))

        # 旧客户端用同一编号补发同一次提交复核（V1 路径）
        replay_v1 = client.post(f"/api/human_review/{review['id']}/actions",
                                json={"action": "提交复核"})
        assert replay_v1.json()["ok"] is True
        # 再用 V2 补发一次
        replay_v2 = client.post("/api/contract/v2/reviews/confirm", json={
            "review_ref": review["登记编号"],
            "selected_topic": "支付退款",  # 试图改写判断
        })
        assert replay_v2.status_code == 200

        final = store.find("human_review", review["id"])
        # 保留首次受理时所选判断，后续提交不覆盖
        assert final["人工判定"] == "账户登录"
        assert final["review_state"] == "confirmed"
        # 回流只发生一次
        assert len(store.rows("label_tool")) == labels_after_first

        # 已确认的真实旧判断仍可按编号回查
        receipt = client.get(f"/api/contract/v2/reviews/{review['登记编号']}").json()
        assert receipt["confirmed"] is True
        assert receipt["selected_topic"] == "账户登录"

    def test_confirm_with_wrong_migration_token_rejected(self):
        _force_low_confidence_setup()
        inquiry_ref, _, review = _create_low_confidence_inquiry()
        client = _client()
        resp = client.post("/api/contract/v2/reviews/confirm", json={
            "review_ref": review["登记编号"],
            "selected_topic": "播放体验",
            "migration_token": "PMC-forged",
        })
        assert resp.status_code == 409

    def test_legacy_confirm_prefers_earliest_generation_on_same_topic(self):
        """同主题存在两代判断时，缺判定身份的旧确认只绑定最早一代。"""
        _force_low_confidence_setup()
        inquiry_ref, gen1, review = _create_low_confidence_inquiry()
        client = _client()
        client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/reestimate",
                    json={"inquiry_ref": inquiry_ref})
        from app.store import store
        # 两代预测同主题；旧确认不带判定身份
        with store.edit("human_review"):
            store.find("human_review", review["id"]).pop("decision_id", None)
        client.post(f"/api/human_review/{review['id']}/actions", json={"action": "提交复核"})
        bound = store.find("human_review", review["id"])["decision_id"]
        assert bound == gen1["decision_id"]
        generations = {
            r["decision_id"]: int(r.get("source_generation", 1) or 1)
            for r in store.rows("intent_predict")
            if r.get("inquiry_ref") == inquiry_ref
        }
        assert generations[bound] == 1


class TestReestimate:

    def test_reestimate_only_once_per_inquiry(self):
        _force_low_confidence_setup()
        inquiry_ref, _, _ = _create_low_confidence_inquiry()
        client = _client()
        first = client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/reestimate",
                            json={"inquiry_ref": inquiry_ref})
        assert first.status_code == 200
        second = client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/reestimate",
                             json={"inquiry_ref": inquiry_ref})
        assert second.status_code == 409

    def test_reestimate_creates_independent_todo(self):
        _force_low_confidence_setup()
        inquiry_ref, gen1, _ = _create_low_confidence_inquiry()
        client = _client()
        result = client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/reestimate",
                             json={"inquiry_ref": inquiry_ref}).json()
        # 旧判断保持不动，新判断独立存在
        old = client.get(f"/api/contract/v2/predictions/{gen1['decision_id']}").json()
        assert old["source_generation"] == 1
        todo = result["review_todo"]
        assert todo["review_state"] == "pending_manual"
        assert todo["decision_id"] == result["prediction"]["decision_id"]


class TestTakeoverAndDetail:

    def test_takeover_awaits_reestimate_then_continues_after_legacy_confirm(self):
        _force_low_confidence_setup()
        inquiry_ref, gen1, review = _create_low_confidence_inquiry()
        client = _client()

        # 先受理重估，产生等待核对的待办
        client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/reestimate",
                    json={"inquiry_ref": inquiry_ref})

        # 旧确认还没写入：接手入口要求等重估核对后另办
        before = client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/takeover",
                             json={"review_ref": review["登记编号"]}).json()
        assert before["guidance"] == "await_reestimate_reconciliation"
        assert before["legacy_confirmation_written"] is False
        assert before["waiting_reestimate"] is True

        # 旧确认实际写入
        client.post(f"/api/human_review/{review['id']}/actions", json={"action": "提交复核"})

        # 再次接手：继续已有办理
        after = client.post(f"/api/contract/v2/inquiries/{inquiry_ref}/takeover",
                            json={"review_ref": review["登记编号"]}).json()
        assert after["guidance"] == "continue_existing"
        assert after["legacy_confirmation_written"] is True
        assert after["legacy_result_applied"] is True

        # 新咨询详情能指出是否已用旧结果接手，以及重估待办
        detail = client.get(f"/api/contract/v2/inquiries/{inquiry_ref}").json()
        assert detail["legacy_takeover"]["legacy_result_applied"] is True
        assert detail["legacy_takeover"]["decision_id"] == gen1["decision_id"]
        assert detail["reestimate"]["requested"] is True
        assert detail["reestimate"]["status"] == "待核对"
        assert detail["reestimate"]["todo"]["review_state"] == "pending_manual"
        assert len(detail["predictions"]) == 2

    def test_detail_without_takeover_reports_not_applied(self):
        _force_low_confidence_setup()
        inquiry_ref, _, _ = _create_low_confidence_inquiry()
        client = _client()
        detail = client.get(f"/api/contract/v2/inquiries/{inquiry_ref}").json()
        assert detail["legacy_takeover"]["legacy_result_applied"] is False
        assert detail["reestimate"]["requested"] is False
