/** V2 预测契约接口封装：迁移凭据、幂等确认、重估、接手与咨询详情。 */
import { request } from './client'
import type {
  InquiryContractDetail,
  MigrationCredential,
  PredictionContract,
  ReestimateResult,
  ReviewReceipt,
  TakeoverGuidance,
} from './contract-v2-types'

const BASE = '/api/contract/v2'

async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let detail = `接口返回 ${response.status}`
    try {
      const body = await response.json()
      if (body?.detail) detail = body.detail
    } catch {
      /* 保留默认错误描述 */
    }
    throw new Error(detail)
  }
  return (await response.json()) as T
}

export async function listPredictionContracts(inquiryRef?: string): Promise<PredictionContract[]> {
  const query = inquiryRef ? `?inquiry_ref=${encodeURIComponent(inquiryRef)}` : ''
  const response = await request(`${BASE}/predictions${query}`)
  const body = await readJson<{ items: PredictionContract[] }>(response)
  return body.items
}

export async function issueMigrationCredential(reviewRef: string): Promise<MigrationCredential> {
  const response = await request(`${BASE}/migration-credential`, {
    method: 'POST',
    body: JSON.stringify({ review_ref: reviewRef }),
  })
  return readJson<MigrationCredential>(response)
}

export type ConfirmReviewInput = {
  reviewRef: string
  selectedTopic?: string
  reviewer?: string
  reason?: string
  migrationToken?: string | null
}

export async function confirmReview(input: ConfirmReviewInput): Promise<ReviewReceipt> {
  const response = await request(`${BASE}/reviews/confirm`, {
    method: 'POST',
    body: JSON.stringify({
      review_ref: input.reviewRef,
      selected_topic: input.selectedTopic || null,
      reviewer: input.reviewer || null,
      reason: input.reason || null,
      migration_token: input.migrationToken ?? null,
    }),
  })
  return readJson<ReviewReceipt>(response)
}

export async function reestimate(inquiryRef: string): Promise<ReestimateResult> {
  const response = await request(`${BASE}/inquiries/${encodeURIComponent(inquiryRef)}/reestimate`, {
    method: 'POST',
    body: JSON.stringify({ inquiry_ref: inquiryRef }),
  })
  return readJson<ReestimateResult>(response)
}

export async function takeover(inquiryRef: string, reviewRef: string): Promise<TakeoverGuidance> {
  const response = await request(`${BASE}/inquiries/${encodeURIComponent(inquiryRef)}/takeover`, {
    method: 'POST',
    body: JSON.stringify({ review_ref: reviewRef }),
  })
  return readJson<TakeoverGuidance>(response)
}

export async function getInquiryContractDetail(inquiryRef: string): Promise<InquiryContractDetail> {
  const response = await request(`${BASE}/inquiries/${encodeURIComponent(inquiryRef)}`)
  return readJson<InquiryContractDetail>(response)
}
