import type {
  AwbListItem,
  BrandConfig,
  ChatMessage,
  ConversationDetailResponse,
  ConversationSummary,
  EvalResults,
  LedgerRow,
  MetricsResponse,
  SandboxNdrResponse,
  TurnResponse,
} from './types';

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: {
      'Content-Type': 'application/json',
      ...(options?.headers ?? {}),
    },
    ...options,
  });

  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) {
        detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
      } else if (body?.error) {
        detail = String(body.error);
      }
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail);
  }

  return res.json() as Promise<T>;
}

export interface ConversationFilters {
  status?: string;
  reason_code?: string;
  brand?: string;
  lang?: string;
  owner?: string;
  search?: string;
}

export const api = {
  getMetrics(): Promise<MetricsResponse> {
    return request<MetricsResponse>('/api/ops/metrics');
  },

  async listConversations(filters: ConversationFilters = {}): Promise<{ items: ConversationSummary[] }> {
    const params = new URLSearchParams();
    Object.entries(filters).forEach(([k, v]) => {
      if (v && v.trim() !== '') params.set(k, v.trim());
    });
    const qs = params.toString();
    const raw = await request<{ items: Array<ConversationSummary & { active_lang?: string }> }>(
      `/api/ops/conversations${qs ? `?${qs}` : ''}`,
    );
    return {
      items: (raw.items ?? []).map((item) => ({
        ...item,
        lang: item.lang ?? item.active_lang ?? 'en',
      })),
    };
  },

  async getConversation(id: string): Promise<ConversationDetailResponse> {
    const raw = await request<ConversationDetailResponse & { write_ledger?: LedgerRow[] }>(
      `/api/ops/conversations/${encodeURIComponent(id)}`,
    );
    return {
      ...raw,
      ledger: raw.ledger ?? raw.write_ledger ?? [],
      timeline: raw.timeline ?? [],
      messages: raw.messages ?? [],
    };
  },

  async takeoverConversation(id: string): Promise<{ conversation: ConversationSummary }> {
    const raw = await request<Record<string, unknown>>(
      `/api/ops/conversations/${encodeURIComponent(id)}/takeover`,
      { method: 'POST' },
    );
    return { conversation: ((raw.conversation as ConversationSummary) ?? (raw as unknown as ConversationSummary)) };
  },

  async releaseConversation(id: string): Promise<{ conversation: ConversationSummary }> {
    const raw = await request<Record<string, unknown>>(
      `/api/ops/conversations/${encodeURIComponent(id)}/release`,
      { method: 'POST' },
    );
    return { conversation: ((raw.conversation as ConversationSummary) ?? (raw as unknown as ConversationSummary)) };
  },

  replyAsOperator(id: string, text: string): Promise<{ message: ChatMessage }> {
    return request<{ message: ChatMessage }>(
      `/api/ops/conversations/${encodeURIComponent(id)}/reply`,
      { method: 'POST', body: JSON.stringify({ text }) },
    );
  },

  sendReminder(id: string): Promise<{ messages: ChatMessage[]; state: string }> {
    return request<{ messages: ChatMessage[]; state: string }>(
      `/api/ops/conversations/${encodeURIComponent(id)}/reminder`,
      { method: 'POST' },
    );
  },

  reconcileLedger(idempotencyKey: string): Promise<{ row: LedgerRow }> {
    return request<{ row: LedgerRow }>(
      `/api/ops/ledger/${encodeURIComponent(idempotencyKey)}/reconcile`,
      { method: 'POST' },
    );
  },

  listBrands(): Promise<{ items: BrandConfig[] }> {
    return request<{ items: BrandConfig[] }>('/api/ops/brands');
  },

  updateBrand(brandId: string, config: Partial<BrandConfig>): Promise<{ brand: BrandConfig }> {
    return request<{ brand: BrandConfig }>(`/api/ops/brands/${encodeURIComponent(brandId)}`, {
      method: 'PUT',
      body: JSON.stringify(config),
    });
  },

  async getEvalResults(): Promise<EvalResults> {
    const raw = await request<EvalResults & { available?: boolean; results?: EvalResults }>('/api/ops/eval-results');
    return raw.results ?? raw;
  },

  createSandboxNdr(payload: {
    reason_code: string;
    language: string;
    customer_name: string;
  }): Promise<SandboxNdrResponse> {
    return request<SandboxNdrResponse>('/api/chat/sandbox-ndr', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  listAwbs(): Promise<{ items: AwbListItem[] }> {
    return request<{ items: AwbListItem[] }>('/api/chat/awbs');
  },

  startChatByAwb(awb: string): Promise<{ conversation_id: string; messages: ChatMessage[] }> {
    return request<{ conversation_id: string; messages: ChatMessage[] }>('/api/chat/conversations', {
      method: 'POST',
      body: JSON.stringify({ awb }),
    });
  },

  sendChatMessage(conversationId: string, text: string): Promise<TurnResponse> {
    return request<TurnResponse>(
      `/api/chat/conversations/${encodeURIComponent(conversationId)}/messages`,
      { method: 'POST', body: JSON.stringify({ text }) },
    );
  },

  sendVoiceTurn(conversationId: string, transcript: string, lang: string): Promise<TurnResponse> {
    return request<TurnResponse>(
      `/api/voice/conversations/${encodeURIComponent(conversationId)}/turn`,
      { method: 'POST', body: JSON.stringify({ transcript, lang }) },
    );
  },
};
