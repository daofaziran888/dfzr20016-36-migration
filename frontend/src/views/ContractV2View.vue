<template>
  <section class="page v2-page">
    <header class="page-head">
      <div>
        <h2>预测契约 V2 工作台</h2>
        <p class="page-desc">
          新版本以独立字段处理主题、可比较数值分数和待复核状态；迁移凭据衔接旧页面正在办理的人工复核，
          同一复核编号最多确认一次，重估与接手互不覆盖。
        </p>
      </div>
      <span class="contract-badge">contract v2</span>
    </header>

    <div class="v2-grid">
      <!-- 左：预测契约列表 -->
      <article class="panel panel-wide">
        <div class="panel-head">
          <h3>预测判断（独立字段 + 判定身份）</h3>
          <form class="inline-form" @submit.prevent="loadPredictions">
            <input v-model="inquiryFilter" placeholder="按咨询编号过滤，如 INQU-0001" data-testid="v2-inquiry-filter" />
            <button class="btn" type="submit">查询</button>
            <button class="btn ghost" type="button" @click="clearFilter">全部</button>
          </form>
        </div>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>判定身份</th>
                <th>咨询</th>
                <th>主题</th>
                <th>分数（数值）</th>
                <th>复核状态</th>
                <th>归属</th>
                <th>代次</th>
                <th>V1 原回执</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in predictions" :key="item.decision_id" :data-testid="`v2-pred-${item.prediction_id}`">
                <td class="mono">{{ item.decision_id }}</td>
                <td class="mono">{{ item.inquiry_ref ?? '—' }}</td>
                <td>{{ item.topic ?? '—' }}</td>
                <td>
                  <strong>{{ item.score.toFixed(4) }}</strong>
                </td>
                <td><span class="state-tag" :class="`state-${item.review_state}`">{{ stateText(item.review_state) }}</span></td>
                <td><span class="state-tag" :class="`prov-${item.provenance}`">{{ provenanceText(item.provenance) }}</span></td>
                <td>第 {{ item.source_generation }} 代</td>
                <td class="muted-cell">{{ item.raw_category }} / {{ item.confidence_text }}</td>
              </tr>
              <tr v-if="!predictions.length">
                <td colspan="8" class="empty-state">暂无 V2 预测契约</td>
              </tr>
            </tbody>
          </table>
        </div>
      </article>

      <!-- 右：迁移凭据 + 幂等确认 -->
      <article class="panel">
        <h3>迁移凭据与复核确认</h3>
        <p class="hint">输入旧页面打开的人工复核记录编号（如 HUMA-0004），补发预测契约迁移凭据。</p>
        <form class="stack-form" @submit.prevent="onIssueCredential">
          <label class="create-field">
            <span>人工复核记录编号</span>
            <input v-model="reviewRef" placeholder="HUMA-0004" data-testid="v2-review-ref" required />
          </label>
          <button class="btn primary" type="submit" :disabled="busy">补发迁移凭据</button>
        </form>

        <div v-if="credential" class="credential-box" data-testid="v2-credential">
          <dl class="kv">
            <dt>迁移凭据</dt>
            <dd class="mono">{{ credential.migration_token }}</dd>
            <dt>幂等键</dt>
            <dd class="mono">{{ credential.idempotency_key }}</dd>
            <dt>指向判定身份</dt>
            <dd class="mono">{{ credential.decision_id ?? '—' }}</dd>
            <dt>历史归属</dt>
            <dd><span class="state-tag" :class="`prov-${credential.provenance}`">{{ provenanceText(credential.provenance) }}</span></dd>
          </dl>
        </div>

        <form class="stack-form" @submit.prevent="onConfirmReview">
          <h4>提交复核（同一编号最多完成一次）</h4>
          <label class="create-field">
            <span>最终选择主题</span>
            <input v-model="selectedTopic" placeholder="如：账户登录" data-testid="v2-selected-topic" />
          </label>
          <label class="create-field">
            <span>复核人</span>
            <input v-model="reviewer" placeholder="坐席姓名" />
          </label>
          <label class="create-field">
            <span>修正原因</span>
            <input v-model="reason" placeholder="可选" />
          </label>
          <button class="btn primary" type="submit" :disabled="busy" data-testid="v2-confirm">幂等确认复核</button>
        </form>
        <p v-if="reviewReceipt" class="receipt" data-testid="v2-review-receipt">
          <span class="state-tag" :class="`state-${reviewReceipt.review_state}`">{{ stateText(reviewReceipt.review_state) }}</span>
          {{ reviewReceipt.message ?? '复核已受理' }}
        </p>
      </article>

      <!-- 左：重估与接手 -->
      <article class="panel">
        <h3>重估与 V2 接手</h3>
        <form class="stack-form" @submit.prevent="onReestimate">
          <label class="create-field">
            <span>咨询编号（同一咨询仅可重估一次）</span>
            <input v-model="reestimateInquiryRef" placeholder="INQU-0001" data-testid="v2-reestimate-ref" required />
          </label>
          <button class="btn primary" type="submit" :disabled="busy">申请一次重估</button>
        </form>
        <p v-if="reestimateResult" class="receipt" data-testid="v2-reestimate-result">
          {{ reestimateResult.message }}
          <br />
          新判定 <span class="mono">{{ reestimateResult.prediction.decision_id }}</span>
          （第 {{ reestimateResult.prediction.source_generation }} 代），待办
          <span class="mono">{{ reestimateResult.review_todo.review_ref }}</span>
        </p>

        <form class="stack-form" @submit.prevent="onTakeover">
          <h4>持迁移凭据从 V2 接手</h4>
          <label class="create-field">
            <span>咨询编号</span>
            <input v-model="takeoverInquiryRef" placeholder="INQU-0001" data-testid="v2-takeover-inquiry" required />
          </label>
          <label class="create-field">
            <span>旧页面复核记录编号</span>
            <input v-model="takeoverReviewRef" placeholder="HUMA-0004" data-testid="v2-takeover-review" required />
          </label>
          <button class="btn primary" type="submit" :disabled="busy">V2 接手判断</button>
        </form>
        <div v-if="takeoverGuidance" class="guidance" :data-guidance="takeoverGuidance.guidance" data-testid="v2-takeover">
          <p :class="takeoverGuidance.guidance === 'continue_existing' ? 'ok-text' : 'warn-text'">
            {{ takeoverGuidance.guidance_text }}
          </p>
          <dl class="kv">
            <dt>旧确认已写入</dt><dd>{{ takeoverGuidance.legacy_confirmation_written ? '是' : '否' }}</dd>
            <dt>已用旧结果接手</dt><dd>{{ takeoverGuidance.legacy_result_applied ? '是' : '否' }}</dd>
            <dt>等待重估核对</dt><dd>{{ takeoverGuidance.waiting_reestimate ? '是' : '否' }}</dd>
          </dl>
        </div>
      </article>

      <!-- 右：咨询详情 -->
      <article class="panel">
        <h3>新咨询详情</h3>
        <form class="inline-form" @submit.prevent="onLoadDetail">
          <input v-model="detailInquiryRef" placeholder="咨询编号 INQU-0001" data-testid="v2-detail-ref" required />
          <button class="btn" type="submit">查看详情</button>
        </form>
        <div v-if="detail" data-testid="v2-detail">
          <dl class="kv">
            <dt>咨询</dt><dd class="mono">{{ detail.inquiry.登记编号 }}</dd>
            <dt>内容</dt><dd>{{ detail.inquiry.咨询内容 }}</dd>
            <dt>已用旧结果接手</dt>
            <dd>
              <span :class="detail.legacy_takeover.legacy_result_applied ? 'ok-text' : 'muted-cell'">
                {{ detail.legacy_takeover.legacy_result_applied ? '是' : '否' }}
              </span>
              <span v-if="detail.legacy_takeover.decision_id" class="mono">（{{ detail.legacy_takeover.decision_id }}）</span>
            </dd>
            <dt>重估</dt>
            <dd>
              <template v-if="detail.reestimate.requested">
                已申请，状态「{{ detail.reestimate.status }}」，待办
                <span class="mono">{{ detail.reestimate.todo?.review_ref }}</span>
              </template>
              <template v-else>未申请</template>
            </dd>
          </dl>
          <h4>该咨询的全部判断</h4>
          <ul class="decision-list">
            <li v-for="pred in detail.predictions" :key="pred.decision_id">
              <span class="mono">{{ pred.decision_id }}</span>
              {{ pred.topic }} · {{ pred.score.toFixed(4) }} · 第{{ pred.source_generation }}代
              <span class="state-tag" :class="`state-${pred.review_state}`">{{ stateText(pred.review_state) }}</span>
            </li>
          </ul>
        </div>
      </article>
    </div>

    <footer class="page-foot">
      <span>提示：旧页面仍走 /api/human_review 与 /api/intent_predict 原格式，本页只消费 V2 契约。</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  confirmReview,
  getInquiryContractDetail,
  issueMigrationCredential,
  listPredictionContracts,
  reestimate,
  takeover,
} from '@/api/contract-v2'
import type {
  InquiryContractDetail,
  MigrationCredential,
  PredictionContract,
  ReestimateResult,
  ReviewReceipt,
  ReviewState,
  TakeoverGuidance,
} from '@/api/contract-v2-types'

const predictions = ref<PredictionContract[]>([])
const inquiryFilter = ref('')
const reviewRef = ref('')
const selectedTopic = ref('')
const reviewer = ref('')
const reason = ref('')
const credential = ref<MigrationCredential | null>(null)
const reviewReceipt = ref<ReviewReceipt | null>(null)
const reestimateInquiryRef = ref('')
const reestimateResult = ref<ReestimateResult | null>(null)
const takeoverInquiryRef = ref('')
const takeoverReviewRef = ref('')
const takeoverGuidance = ref<TakeoverGuidance | null>(null)
const detailInquiryRef = ref('')
const detail = ref<InquiryContractDetail | null>(null)
const busy = ref(false)
const errorMessage = ref('')

const STATE_TEXT: Record<ReviewState, string> = {
  pending_manual: '待人工复核',
  confirmed: '已确认',
  auto_accepted: '自动通过',
  needs_reconciliation: '待核对',
}

function stateText(state: ReviewState): string {
  return STATE_TEXT[state] ?? state
}

function provenanceText(provenance: string): string {
  return provenance === 'real' ? '真实判断' : '待核对'
}

function fail(error: unknown) {
  errorMessage.value = error instanceof Error ? error.message : 'V2 接口调用失败'
}

async function loadPredictions() {
  errorMessage.value = ''
  try {
    predictions.value = await listPredictionContracts(inquiryFilter.value.trim() || undefined)
  } catch (error) {
    fail(error)
  }
}

function clearFilter() {
  inquiryFilter.value = ''
  void loadPredictions()
}

async function onIssueCredential() {
  errorMessage.value = ''
  busy.value = true
  try {
    credential.value = await issueMigrationCredential(reviewRef.value.trim())
    takeoverReviewRef.value = reviewRef.value.trim()
  } catch (error) {
    fail(error)
  } finally {
    busy.value = false
  }
}

async function onConfirmReview() {
  errorMessage.value = ''
  busy.value = true
  try {
    reviewReceipt.value = await confirmReview({
      reviewRef: reviewRef.value.trim(),
      selectedTopic: selectedTopic.value.trim(),
      reviewer: reviewer.value.trim(),
      reason: reason.value.trim(),
      migrationToken: credential.value?.migration_token ?? null,
    })
    await loadPredictions()
    if (detailInquiryRef.value) await onLoadDetail()
  } catch (error) {
    fail(error)
  } finally {
    busy.value = false
  }
}

async function onReestimate() {
  errorMessage.value = ''
  busy.value = true
  try {
    reestimateResult.value = await reestimate(reestimateInquiryRef.value.trim())
    detailInquiryRef.value = reestimateInquiryRef.value.trim()
    await Promise.all([loadPredictions(), onLoadDetail()])
  } catch (error) {
    fail(error)
  } finally {
    busy.value = false
  }
}

async function onTakeover() {
  errorMessage.value = ''
  busy.value = true
  try {
    takeoverGuidance.value = await takeover(
      takeoverInquiryRef.value.trim(),
      takeoverReviewRef.value.trim(),
    )
    detailInquiryRef.value = takeoverInquiryRef.value.trim()
    await onLoadDetail()
  } catch (error) {
    fail(error)
  } finally {
    busy.value = false
  }
}

async function onLoadDetail() {
  errorMessage.value = ''
  try {
    detail.value = await getInquiryContractDetail(detailInquiryRef.value.trim())
  } catch (error) {
    fail(error)
  }
}

onMounted(loadPredictions)
</script>

<style scoped>
.v2-page .contract-badge {
  background: #1f6feb;
  color: #fff;
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
}
.v2-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
}
.panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
}
.panel-wide {
  grid-column: 1 / -1;
}
.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.panel h3 {
  margin: 0 0 10px;
  font-size: 15px;
}
.panel h4 {
  margin: 14px 0 6px;
  font-size: 13px;
}
.inline-form {
  display: flex;
  gap: 8px;
}
.inline-form input,
.stack-form input {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 7px 9px;
}
.stack-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 10px;
}
.hint {
  color: var(--muted);
  font-size: 12px;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
.muted-cell {
  color: var(--muted);
  font-size: 12px;
}
.state-tag {
  display: inline-block;
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 12px;
  background: #eef2f7;
  color: #334155;
  white-space: nowrap;
}
.state-pending_manual { background: #fef3c7; color: #92400e; }
.state-confirmed { background: #dcfce7; color: #166534; }
.state-auto_accepted { background: #dbeafe; color: #1e40af; }
.state-needs_reconciliation { background: #fee2e2; color: #991b1b; }
.prov-real { background: #dcfce7; color: #166534; }
.prov-needs_reconciliation { background: #fee2e2; color: #991b1b; }
.credential-box {
  margin-top: 12px;
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 10px;
  background: #f8fafc;
}
.kv {
  display: grid;
  grid-template-columns: 120px 1fr;
  gap: 6px 10px;
  margin: 0;
}
.kv dt {
  color: var(--muted);
  font-size: 12px;
}
.kv dd {
  margin: 0;
  font-size: 13px;
}
.receipt {
  margin-top: 10px;
  font-size: 13px;
  background: #f8fafc;
  border-radius: 8px;
  padding: 8px 10px;
}
.guidance {
  margin-top: 12px;
  border-radius: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border);
}
.guidance[data-guidance='continue_existing'] { background: #f0fdf4; }
.guidance[data-guidance='await_reestimate_reconciliation'] { background: #fffbeb; }
.ok-text { color: #166534; font-weight: 600; }
.warn-text { color: #92400e; font-weight: 600; }
.decision-list {
  list-style: none;
  padding: 0;
  margin: 8px 0 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.decision-list li {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  font-size: 13px;
  background: #f8fafc;
  border-radius: 6px;
  padding: 6px 8px;
}
</style>
