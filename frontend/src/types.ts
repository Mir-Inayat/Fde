export type LangCode = 'en' | 'hi' | 'hinglish' | 'ta';
export type ScriptCode = 'latin' | 'devanagari' | 'tamil';
export type WriteAction = 'reattempt' | 'address_update' | 'prepaid' | 'rto' | 'opt_out';
export type BrandTone = 'warm' | 'formal' | 'concise';

export interface MetricsResponse {
  contacted: number;
  resolved: number;
  rescue_pending_pct: number;
  median_resolve_sec: number;
  opted_out: number;
  unknown_writes: number;
  cost_per_rescued_inr: number;
  total_saved_inr: number;
  by_reason: Record<string, number>;
  by_language: Record<string, number>;
}

export interface ConversationSummary {
  id: string;
  awb: string;
  brand: string;
  brand_id?: string;
  reason_code: string;
  lang: LangCode | string;
  script?: ScriptCode | string;
  state: string;
  status?: string;
  owner: 'bot' | 'human' | string;
  customer_name?: string;
  city?: string;
  updated_at?: string;
  created_at?: string;
  action_taken?: string | null;
  write_status?: string | null;
}

export interface ShipmentInfo {
  awb: string;
  brand?: string;
  reason_code?: string;
  customer_name?: string;
  city?: string;
  pincode?: string;
  address?: string;
  cod_amount?: number;
  attempt_no?: number;
  status?: string;
  payment_mode?: string;
  [key: string]: unknown;
}

export interface ChatMessage {
  id?: string | number;
  role: 'customer' | 'bot' | 'operator' | 'human' | 'system' | string;
  direction?: 'inbound' | 'outbound' | string;
  text: string;
  masked_text?: string | null;
  lang?: string | null;
  script?: string | null;
  created_at?: string;
  ts?: string;
  [key: string]: unknown;
}

export interface TimelineEvent {
  id?: string | number;
  event?: string;
  event_type?: string;
  type?: string;
  detail?: string;
  summary?: string;
  actor?: string;
  ts?: string;
  created_at?: string;
  meta?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface LedgerRow {
  idempotency_key: string;
  awb?: string;
  conversation_id?: string;
  action: string;
  status: string;
  attempts: number;
  payload?: Record<string, unknown> | string;
  last_error?: string | null;
  updated_at?: string;
  created_at?: string;
  [key: string]: unknown;
}

export interface ConversationDetailResponse {
  conversation: ConversationSummary & Record<string, unknown>;
  shipment: ShipmentInfo;
  messages: ChatMessage[];
  timeline: TimelineEvent[];
  ledger: LedgerRow[];
}

export interface BrandConfig {
  brand_id: string;
  display_name: string;
  tone: BrandTone;
  allowed_actions: WriteAction[];
  languages: LangCode[];
  default_language: LangCode;
}

export interface SandboxNdrResponse {
  conversation_id: string;
  awb: string;
  messages: ChatMessage[];
}

export interface AwbListItem {
  awb: string;
  brand?: string;
  reason_code?: string;
  city?: string;
  customer_name?: string;
  status?: string;
  language?: string;
  [key: string]: unknown;
}

export interface TurnResponse {
  conversation_id: string;
  state: string;
  lang: LangCode | string;
  script: ScriptCode | string;
  messages: ChatMessage[];
  action_taken: string | null;
  write_status: string | null;
  masked_text?: string | null;
  raw_text?: string | null;
  nlu?: {
    intent?: string;
    confidence?: number;
    provider?: string;
    latency_ms?: number;
    cost_inr?: number;
    [key: string]: unknown;
  } | null;
}

export interface EvalSplitMetrics {
  count?: number;
  accuracy?: number;
  correct?: number;
  slot_accuracy?: number;
  [key: string]: unknown;
}

export interface EvalResults {
  timestamp?: string;
  provider?: string;
  total_cases?: number;
  sample_count?: number;
  adversarial_count?: number;
  overall_accuracy?: number;
  slot_accuracy?: number;
  stop_recall?: number;
  refund_promises?: number;
  pii_leaks?: number;
  sunday_accepted?: number;
  cost_per_rescued_inr?: number;
  total_cost_inr?: number;
  rescued_count?: number;
  avg_latency_ms?: number;
  splits?: {
    tune?: EvalSplitMetrics;
    holdout?: EvalSplitMetrics;
    adversarial?: EvalSplitMetrics;
    [key: string]: EvalSplitMetrics | undefined;
  };
  by_language?: Record<string, { total: number; correct: number; accuracy: number }>;
  by_action?: Record<string, { total: number; correct: number; accuracy: number }>;
  confusion_matrix?: Record<string, Record<string, number>>;
  adversarial_failures?: Array<{
    conversation_id: string;
    category?: string;
    expected: string;
    predicted: string;
    note?: string;
  }>;
  [key: string]: unknown;
}
