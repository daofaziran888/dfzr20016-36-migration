/** V2 预测契约的独立字段与回执类型。 */

export type ReviewState =
  | 'pending_manual'
  | 'confirmed'
  | 'auto_accepted'
  | 'needs_reconciliation'

export type Provenance = 'real' | 'needs_reconciliation'

export type PredictionContract = {
  contract_version: 'v2'
  prediction_id: number
  decision_id: string
  inquiry_ref: string | null
  topic: string | null
  score: number
  review_state: ReviewState
  provenance: Provenance
  raw_category: string | null
  confidence_text: string
  predicted_at: string | null
  source_generation: number
  record_status: string | null
  登记编号: string | null
  备注说明: string | null
}

export type ReviewReceipt = {
  contract_version: 'v2'
  review_id: number
  review_ref: string
  decision_id: string | null
  topic: string | null
  selected_topic: string | null
  review_state: ReviewState
  provenance: Provenance
  confirmed: boolean
  reviewer: string | null
  record_status: string | null
  登记编号: string | null
  message?: string
  idempotency_key?: string
}

export type MigrationCredential = {
  contract_version: 'v2'
  review_ref: string
  migration_token: string
  idempotency_key: string
  decision_id: string | null
  provenance: Provenance
  review_state: ReviewState | null
  legacy_prediction: PredictionContract | null
  review_receipt: ReviewReceipt
}

export type TakeoverGuidance = {
  ok: boolean
  contract_version: 'v2'
  inquiry_ref: string
  migration_token: string
  guidance: 'continue_existing' | 'await_reestimate_reconciliation'
  guidance_text: string
  legacy_confirmation_written: boolean
  legacy_result_applied: boolean
  waiting_reestimate: boolean
  review_receipt: ReviewReceipt
}

export type InquiryContractDetail = {
  contract_version: 'v2'
  inquiry_ref: string
  inquiry: {
    登记编号: string | null
    咨询内容: string | null
    负责人: string | null
    status: string | null
  }
  predictions: PredictionContract[]
  reviews: ReviewReceipt[]
  legacy_takeover: {
    review_ref: string | null
    decision_id: string | null
    legacy_result_applied: boolean
    confirmed_review: ReviewReceipt | null
  }
  reestimate: {
    requested: boolean
    status: string | null
    decision_id: string | null
    prediction: PredictionContract | null
    todo: ReviewReceipt | null
  }
}

export type ReestimateResult = {
  ok: boolean
  message: string
  prediction: PredictionContract
  review_todo: ReviewReceipt
}
