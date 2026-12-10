/**
 * Client for the saved, per-user assistant chats (`/api/v1/chat/*` on the RAG API).
 *
 * The browser sends a question, gets ids back at once, and then only READS the saved conversation. The answer is made in the background on the
 * server and written to the database as it goes, so minimising, closing or refreshing the panel never loses it.
 */

import type { RagAssistantMode, RagQueryResult } from "./rag-client";
import { getRagApiUrl } from "./rag-client";

export type ChatMessageStatus = "running" | "done" | "error" | "cancelled" | "interrupted";

export interface ChatMessage {
  message_id: string;
  conversation_id: string;
  seq: number;
  role: "user" | "assistant";
  text: string;
  context: string | null;
  status: ChatMessageStatus;
  /** Live progress line while the answer is being made. */
  progress: string | null;
  /** The answer streamed so far (the whole draft, not a delta). */
  draft: string;
  /** The full answer payload once done (the same shape the streaming endpoint's `done` event carried). */
  response: RagQueryResult | null;
  error: string | null;
  change_run_id: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ChatConversation {
  conversation_id: string;
  title: string;
  created_at: string | null;
  updated_at: string | null;
  message_count: number;
  running: boolean;
}

export interface ChatSendResult {
  conversation_id: string;
  user_message_id: string;
  assistant_message_id: string;
}

/** A failed request, keeping the HTTP status so callers can tell "gone" (404) and "busy" (409) from a network failure. */
export class ChatApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ChatApiError";
  }
}

async function call<T>(path: string, init: RequestInit = {}, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${getRagApiUrl()}/api/v1/chat${path}`, {
    credentials: "same-origin",
    ...init,
    signal,
    headers: { accept: "application/json", ...(init.body ? { "content-type": "application/json" } : {}), ...init.headers },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* not JSON: keep the status line */
    }
    throw new ChatApiError(detail, response.status);
  }
  return (await response.json()) as T;
}

export const listConversations = (signal?: AbortSignal) =>
  call<{ conversations: ChatConversation[] }>("/conversations", {}, signal).then((r) => r.conversations);

export const createConversation = () => call<ChatConversation>("/conversations", { method: "POST" });

export const renameConversation = (id: string, title: string) =>
  call<{ ok: boolean }>(`/conversations/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ title }) });

export const deleteConversation = (id: string) =>
  call<{ ok: boolean }>(`/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });

export const getMessages = (id: string, afterSeq = 0, signal?: AbortSignal) =>
  call<{ messages: ChatMessage[] }>(`/conversations/${encodeURIComponent(id)}/messages?after_seq=${afterSeq}`, {}, signal).then((r) => r.messages);

export const sendMessage = (query: string, conversationId: string | null, mode: RagAssistantMode, signal?: AbortSignal) =>
  call<ChatSendResult>("/messages", { method: "POST", body: JSON.stringify({ query, conversation_id: conversationId, mode }) }, signal);

export const cancelMessage = (id: string) =>
  call<{ cancelled: boolean }>(`/messages/${encodeURIComponent(id)}/cancel`, { method: "POST" });
