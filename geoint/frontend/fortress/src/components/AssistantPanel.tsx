import { useAppStore } from "@geoint/core";
import { formatDatesInText } from "@app/lib/date-format";
import { closeReview, openReview, confirmLeaveReview } from "../review/loader";
import { getReview } from "../review/store";
import type { MapController } from "@geoint/map";
import { clearMosaicBoundsOverlay } from "@geoint/plugins";
import { Button, Textarea, cn } from "@geoint/ui";
import { AlertCircle, Check, ChevronDown, Copy, Download, History, Info, Loader2, MapPin, Plus, RotateCcw, Send, Sparkles, Square, Trash2, X, ZoomIn } from "lucide-react";
import {
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type RefObject,
  useEffect,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import assistantIcon from "../assets/assistant-launcher-icon.png";
import { copyTextToClipboard } from "@app/lib/clipboard";
import { cdOutputZipUrl } from "@app/lib/assistant/cd-outputs-client";
import { useOptionalSession } from "@app/access/SessionContext";
import { renderAssistantMarkdown } from "../lib/assistant/markdown";
import {
  boundsFromChangeDetection,
  checkRagApiHealth,
  type RagApiConnectionStatus,
  type RagAssistantMode,
  type RagChangeDetection,
} from "../lib/assistant/rag-client";
import { AssistantCancelledError, AssistantSession, type AssistantStreamEvent, finalTextOf } from "../lib/assistant/session";
import { type ChatConversation, type ChatMessage, deleteConversation, getMessages, listConversations } from "../lib/assistant/chat-api";
// Paired with MapCanvas so it suspends pointer interaction while dragging.
import { PANEL_RESIZE_END_EVENT, PANEL_RESIZE_START_EVENT } from "@app/lib/panel-resize";

const DEFAULT_PANEL_WIDTH = 360;
const MIN_PANEL_WIDTH = 260;
const MAX_PANEL_WIDTH = 640;

// The assistant always runs in the fuller routing mode -- change detection,
// stored analytics, and general questions are all handled without the user
// choosing anything. See RagAssistantMode's own doc comment for what the API
// value itself controls.
const ASSISTANT_MODE: RagAssistantMode = "hybrid";


/** One rendered turn in the conversation transcript. */
interface Turn {
  /** Stable, monotonic id — used as the React key and to target updates. */
  id: number;
  role: "user" | "assistant" | "error";
  text: string;
  /** Last live progress line from the RAG pipeline, shown while `text` is
   * still empty; cleared once the final summary arrives. */
  status?: string;
  /** Deterministic change-detection figures for this turn, if the question
   * resolved to a region + time window, rendered as a stat card. */
  details?: RagChangeDetection;
  /** Why the backend chose these dates/inputs (window, T1/T2, cloud gaps);
   * rendered collapsed under the answer. */
  notes?: string[];
}

/** Collapsed "Why these dates?" disclosure under an assistant answer. */
function AnswerNotes({ notes }: { notes: string[] }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const aboutDates = notes.some((n) => /Before \(T1\)|After \(T2\)|Window:|Dates read as/i.test(n));
  const label = aboutDates ? t("assistant.notesDates") : t("assistant.notes");
  return (
    <div className="mt-2">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1 rounded-full border border-border bg-muted/40 px-2.5 py-0.5 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
      >
        <Info className="h-3 w-3" />
        {open ? t("assistant.notesHide") : label}
        <ChevronDown className={cn("h-3 w-3 transition-transform", open && "rotate-180")} />
      </button>
      {open ? (
        <div
          className={cn(
            "mt-1.5 rounded-md border border-border bg-muted/30 px-3 py-2 text-xs leading-relaxed text-foreground",
            "[&_ul]:my-0 [&_ul]:list-disc [&_ul]:space-y-1 [&_ul]:ps-4 [&_strong]:font-semibold",
          )}
          dangerouslySetInnerHTML={{
            __html: renderAssistantMarkdown(formatDatesInText(notes.map((n) => `- ${n}`).join("\n"))),
          }}
        />
      ) : null}
    </div>
  );
}

interface AssistantPanelProps {
  mapControllerRef: RefObject<MapController | null>;
}

/** Format a number of square kilometers for the details card: enough
 * precision to be useful without a wall of trailing digits. */
function formatAreaSqKm(value: number): string {
  return `${value.toLocaleString(undefined, { maximumFractionDigits: 3 })} km²`;
}

/** Format a pixel count for the details card (thousands separators, no decimals --
 * pixel counts are always whole numbers). */
function formatPixels(value: number): string {
  return `${value.toLocaleString(undefined, { maximumFractionDigits: 0 })} px`;
}

/**
 * How much a resolved region changed, banded for the details card's accent
 * color and badge. Purely a legibility aid — not a claim about
 * significance — so the bands are wide and the labels stay descriptive
 * ("Major"/"Minor") rather than alarmist.
 */
type ChangeSeverity = "critical" | "high" | "routine" | "minimal";

function classifyChangeSeverity(percentage: number): ChangeSeverity {
  if (percentage >= 10) return "critical";
  if (percentage >= 5) return "high";
  if (percentage >= 1) return "routine";
  return "minimal";
}

const SEVERITY_CLASSES: Record<ChangeSeverity, { border: string; text: string; dot: string }> = {
  critical: {
    border: "border-s-red-500",
    text: "text-red-600 dark:text-red-400",
    dot: "bg-red-500",
  },
  high: {
    border: "border-s-amber-500",
    text: "text-amber-600 dark:text-amber-400",
    dot: "bg-amber-500",
  },
  routine: {
    border: "border-s-emerald-500",
    text: "text-emerald-600 dark:text-emerald-400",
    dot: "bg-emerald-500",
  },
  minimal: {
    border: "border-s-border",
    text: "text-muted-foreground",
    dot: "bg-muted-foreground",
  },
};

/**
 * Compact "stat card" of deterministic change-detection figures, shown under
 * an assistant reply that resolved to a region + time window. Blank fields
 * (the API returns them as `null` when unknown) are simply omitted rather
 * than shown as "—", so a partial result doesn't look broken — nothing here
 * is a guessed/default value.
 */
function ChangeDetectionCard({
  details,
  onViewImagery,
  loadingImagery,
  resultMessage,
}: {
  details: RagChangeDetection;
  onViewImagery?: () => void;
  loadingImagery?: boolean;
  resultMessage?: string;
}) {
  const { t } = useTranslation();
  const rows: { label: string; value: string; mono?: boolean }[] = [];
  if (details.center_lat != null && details.center_lon != null) {
    rows.push({
      label: t("assistant.details.center"),
      value: `${details.center_lat.toFixed(4)}°, ${details.center_lon.toFixed(4)}°`,
      mono: true,
    });
  }
  if (details.comparison_period) {
    rows.push({ label: t("assistant.details.period"), value: formatDatesInText(details.comparison_period) });
  }
  if (details.total_region_area_sq_km != null) {
    rows.push({
      label: t("assistant.details.areaAnalyzedKm"),
      value: formatAreaSqKm(details.total_region_area_sq_km),
    });
  }
  if (details.image_total_pixels != null) {
    rows.push({
      label: t("assistant.details.areaAnalyzedPx"),
      value: formatPixels(details.image_total_pixels),
    });
  }
  if (details.cloud_excluded_area_sq_km != null) {
    rows.push({
      label: t("assistant.details.cloudExcludedAreaKm"),
      value: formatAreaSqKm(details.cloud_excluded_area_sq_km),
    });
  }
  if (details.valid_area_sq_km != null) {
    rows.push({
      label: t("assistant.details.validAreaKm"),
      value: formatAreaSqKm(details.valid_area_sq_km),
    });
  }
  if (details.valid_pixels != null) {
    rows.push({
      label: t("assistant.details.validAreaPx"),
      value: formatPixels(details.valid_pixels),
    });
  }
  if (details.area_changed_sq_km != null) {
    rows.push({
      label: t("assistant.details.areaChangedKm"),
      value: formatAreaSqKm(details.area_changed_sq_km),
    });
  }
  if (details.changed_pixels != null) {
    rows.push({
      label: t("assistant.details.areaChangedPx"),
      value: formatPixels(details.changed_pixels),
    });
  }
  if (details.feature_count != null) {
    rows.push({
      label: t("assistant.details.featureCount"),
      value: details.feature_count.toLocaleString(),
    });
  }
  if (details.significant_feature_count != null) {
    rows.push({
      label: t("assistant.details.significantFeatureCount"),
      value: details.significant_feature_count.toLocaleString(),
    });
  }
  if (details.change_percentage != null) {
    rows.push({
      label: t("assistant.details.changePercent"),
      value: `${details.change_percentage.toFixed(2)}%`,
    });
  }
  if (rows.length === 0 && !details.location_name) return null;

  const severity =
    details.change_percentage != null ? classifyChangeSeverity(details.change_percentage) : null;
  const severityClasses = severity ? SEVERITY_CLASSES[severity] : SEVERITY_CLASSES.minimal;

  return (
    <div className={cn("mt-2 rounded-md border border-s-4 bg-muted/40 p-2.5 text-xs", severityClasses.border)}>
      <div className="mb-1.5 flex items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 font-semibold uppercase tracking-wide text-muted-foreground">
          <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", severityClasses.dot)} />
          {t("assistant.details.title")}
          {severity ? (
            <span className={cn("font-semibold normal-case", severityClasses.text)}>
              · {t(`assistant.details.severity.${severity}`)}
            </span>
          ) : null}
        </div>
        {details.location_name ? (
          <div className="flex items-center gap-1 font-medium text-foreground">
            <MapPin className="h-3.5 w-3.5 text-muted-foreground" />
            {details.location_name}
          </div>
        ) : null}
      </div>
      <div className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        {rows.map((row) => (
          <div key={row.label} className="contents">
            <span className="text-muted-foreground">{row.label}</span>
            <span
              className={cn(
                "text-end font-medium tabular-nums",
                row.mono && "font-mono text-[11px] tracking-tight",
              )}
            >
              {row.value}
            </span>
          </div>
        ))}
      </div>
      {onViewImagery || details.file_id ? (
        <div className="mt-2 flex gap-1.5">
          {onViewImagery ? (
            <button
              type="button"
              className="flex flex-1 items-center justify-center gap-1.5 rounded border bg-background px-2 py-1 font-medium text-foreground transition-colors hover:bg-accent disabled:opacity-60"
              onClick={onViewImagery}
              disabled={loadingImagery}
            >
              {loadingImagery ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <ZoomIn className="h-3.5 w-3.5" />
              )}
              {loadingImagery
                ? t("assistant.details.loadingImagery")
                : t("assistant.details.viewImagery")}
            </button>
          ) : null}
          {details.file_id ? (
            <a
              href={cdOutputZipUrl(details.file_id, {
                locationName: details.location_name,
                preDate: details.pre_date,
                postDate: details.post_date,
              })}
              download
              title={t("assistant.details.downloadAll")}
              className="flex shrink-0 items-center justify-center gap-1.5 rounded border bg-background px-2 py-1 font-medium text-foreground transition-colors hover:bg-accent"
            >
              <Download className="h-3.5 w-3.5" />
              {!onViewImagery ? t("assistant.details.downloadAll") : null}
            </a>
          ) : null}
        </div>
      ) : null}
      {resultMessage ? (
        <p className="mt-1.5 text-[10px] text-muted-foreground">{formatDatesInText(resultMessage)}</p>
      ) : null}
    </div>
  );
}

/** Header connection-status dot + label, reflecting whether the RAG API is
 * reachable — checked once per panel open (see the effect in the component
 * below) so a misconfigured/unreachable backend is visible before the user
 * even sends a message, instead of surfacing only as a send-time error. */
function ConnectionIndicator({ status }: { status: RagApiConnectionStatus | "checking" }) {
  const { t } = useTranslation();
  const meta: Record<typeof status, { dot: string; label: string }> = {
    checking: { dot: "bg-muted-foreground animate-pulse", label: t("assistant.connection.checking") },
    online: { dot: "bg-emerald-500", label: t("assistant.connection.online") },
    offline: { dot: "bg-red-500", label: t("assistant.connection.offline") },
    unconfigured: { dot: "bg-amber-500", label: t("assistant.connection.unconfigured") },
  };
  const { dot, label } = meta[status];
  return (
    <span className="mt-0.5 flex items-center gap-1 text-[10px] text-muted-foreground" title={label}>
      <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", dot)} />
      {label}
    </span>
  );
}


/**
 * The natural-language assistant: a global workspace chat panel backed by the
 * satellite change-detection RAG API (`../../lib/assistant/rag-client.ts`,
 * `../../lib/assistant/session.ts`) — ask about a region and a time window,
 * and it resolves the location, runs change detection, and summarizes the
 * result. Rendered only while open.
 *
 * @param mapControllerRef - Live map controller, used by the details card's
 * "Zoom to region" action to fly to the resolved location.
 */
/** The sectors a region-limited account may ask about (null for accounts that see everything). */
function useAssignedSectors(): string[] | null {
  const session = useOptionalSession();
  const limited = !!session && session.session.regionScope === "granted";
  const [names, setNames] = useState<string[] | null>(null);
  useEffect(() => {
    if (!limited) { setNames(null); return; }
    let live = true;
    fetch("/mosaics/locations", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : null))
      .then((b) => { if (live && b?.locations) setNames((b.locations as { location_name: string }[]).map((l) => l.location_name).sort()); })
      .catch(() => undefined);
    return () => { live = false; };
  }, [limited]);
  return limited ? names ?? [] : null;
}

export function AssistantPanel({ mapControllerRef }: AssistantPanelProps) {
  const { t } = useTranslation();
  const assignedSectors = useAssignedSectors();
  const setAssistantOpen = useAppStore((s) => s.setAssistantOpen);

  const sectionRef = useRef<HTMLElement>(null);
  const outputRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  // Session-local prompt history. `null` means the user is editing a fresh
  // draft; otherwise it is the recalled entry's index.
  const promptHistoryRef = useRef<string[]>([]);
  const promptHistoryIndexRef = useRef<number | null>(null);
  const promptDraftRef = useRef("");
  // Guards a synchronous double-submit before `running` re-renders.
  const runningRef = useRef(false);
  // Generation that was stopped (0 = none), so a stopped run's rejection isn't
  // shown as an error even after a newer send has started.
  const cancelledGenerationRef = useRef(0);
  // Monotonic id source for transcript turns (stable React keys + update target).
  const turnIdRef = useRef(0);
  // Identifies the current send so a stopped run's cleanup can't reset the
  // running state of a newer send started right after Stop.
  const sendGenerationRef = useRef(0);
  // Tears down an in-flight drag's window listeners if the panel unmounts
  // mid-drag (e.g. the user closes it while dragging).
  const resizeCleanupRef = useRef<(() => void) | null>(null);

  // On a narrow screen the dock takes a third of the width (not a fixed 360 px), so the map and an open Layers/review panel keep room.
  const [width, setWidth] = useState(() => (typeof window !== "undefined" && window.innerWidth < 1100 ? Math.max(MIN_PANEL_WIDTH, Math.min(DEFAULT_PANEL_WIDTH, Math.round(window.innerWidth * 0.34))) : DEFAULT_PANEL_WIDTH));

  const [turns, setTurns] = useState<Turn[]>([]);
  // The saved chats of this user and which one is open (a new chat has no id until its first question is sent).
  const [conversations, setConversations] = useState<ChatConversation[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [running, setRunning] = useState(false);
  // Which reply's "Copy" button most recently showed its checkmark confirmation.
  const [copiedTurnId, setCopiedTurnId] = useState<number | null>(null);
  const [connection, setConnection] = useState<RagApiConnectionStatus | "checking">("checking");
  // Which turn's "View imagery" is currently fetching before/after mosaics +
  // the change overlay, so only that card's button shows a spinner.
  const [imageryLoadingTurnId, setImageryLoadingTurnId] = useState<number | null>(null);
  // A brief summary of what "View imagery" just added (or that it found
  // nothing), so success looks different from silently doing nothing.
  const [imageryResult, setImageryResult] = useState<{ turnId: number; message: string } | null>(
    null,
  );
  // The before/after mosaic pair the compare scrubber crossfades, when both
  // were found; null hides the scrubber.

  // One session per mounted panel; conversation history lives inside it.
  const sessionRef = useRef<AssistantSession | null>(null);
  sessionRef.current ??= new AssistantSession();
  const session = sessionRef.current;

  // Closing or minimising the panel only stops WATCHING: the answer keeps being made on the server and is saved, and the panel picks it up again
  // (see the load effect below) when it is reopened.
  useEffect(() => () => session.detach(), [session]);

  // On unmount mid-drag, tear down the drag's window listeners.
  useEffect(() => () => resizeCleanupRef.current?.(), []);

  // Ping the RAG API once per panel open, so a misconfigured/unreachable
  // backend is visible in the header before the user sends anything.
  useEffect(() => {
    const controller = new AbortController();
    setConnection("checking");
    void checkRagApiHealth(controller.signal).then((status) => {
      if (!controller.signal.aborted) setConnection(status);
    });
    return () => controller.abort();
  }, []);

  // "View imagery"'s bbox overlay (showMosaicBoundsOverlay above) is drawn
  // straight on the map, outside React/the Layers panel -- clear it when
  // this panel closes, or it would be stranded on the map with nothing left
  // in the UI to have shown it (the same stray-overlay bug the Mosaic
  // Timeline's own version of this had, fixed by watchForDirectLayerRemoval
  // in mosaic-timeline.ts).
  useEffect(() => {
    return () => clearMosaicBoundsOverlay(mapControllerRef.current?.getMap?.());
    // eslint-disable-next-line react-hooks/exhaustive-deps -- unmount-only cleanup.
  }, []);

  // Keep the latest turn in view.
  useEffect(() => {
    if (turns.length === 0) return;
    const el = outputRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns]);

  // Auto-grow the input with its content (up to ~6 lines), for every source
  // of change — typing, sending (clears it), and prompt-history recall
  // (Up/Down arrows) — not just direct typing, so the box reliably shrinks
  // back down after a long multi-line question is sent.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 144)}px`;
  }, [input]);

  /** Show the events of one answer in the transcript, whether it was just asked or is being resumed from the saved chat. */
  const consume = async (events: AsyncGenerator<AssistantStreamEvent>, assistantId: number, myGeneration: number) => {
    try {
      for await (const event of events) {
        if (event.type === "status") {
          setTurns((prev) =>
            prev.map((turn) => (turn.id === assistantId ? { ...turn, status: event.text } : turn)),
          );
          continue;
        }
        if (event.type === "notes") {
          setTurns((prev) =>
            prev.map((turn) => (turn.id === assistantId ? { ...turn, notes: event.notes } : turn)),
          );
          continue;
        }
        if (event.type === "details") {
          setTurns((prev) =>
            prev.map((turn) =>
              turn.id === assistantId ? { ...turn, details: event.changeDetection } : turn,
            ),
          );
          continue;
        }
        if (event.type === "draft") {
          // Live token draft: shown as it streams, replaced in place by the final text. An empty draft means "discard what was said so far":
          // the words already on screen stay until the real answer replaces them, instead of blinking back to the loading bubble.
          setTurns((prev) =>
            prev.map((turn) => {
              if (turn.id !== assistantId) return turn;
              if (!event.text) return turn.text ? { ...turn, status: turn.status ?? "Checking the data…" } : turn;
              return { ...turn, text: event.text, status: undefined };
            }),
          );
          continue;
        }
        // event.type === "text": the final, verified answer. It replaces the streamed draft (the backend may have corrected it).
        setTurns((prev) =>
          prev.map((turn) =>
            turn.id === assistantId ? { ...turn, text: event.text, status: undefined } : turn,
          ),
        );
      }
    } catch (error) {
      // Stopping is not an error to show. A newer send or a switched chat must not unmask this older run's cancellation as a failure either.
      const stopped = error instanceof AssistantCancelledError || cancelledGenerationRef.current === myGeneration;
      if (!stopped && sendGenerationRef.current === myGeneration) {
        const message = error instanceof Error ? error.message : String(error);
        const errorId = (turnIdRef.current += 1);
        setTurns((prev) => [...prev, { id: errorId, role: "error", text: message }]);
      }
    } finally {
      // Drop the assistant turn if it never produced text (e.g. an errored or stopped run).
      if (sendGenerationRef.current === myGeneration) {
        setTurns((prev) =>
          prev.filter(
            (turn) => !(turn.id === assistantId && turn.role === "assistant" && !turn.text),
          ),
        );
        runningRef.current = false;
        setRunning(false);
        void refreshConversations();
      }
    }
  };

  const send = async (promptOverride?: string) => {
    const prompt = (promptOverride ?? input).trim();
    if (!prompt || runningRef.current) return;
    const history = promptHistoryRef.current;
    if (history.at(-1) !== prompt) history.push(prompt);
    promptHistoryIndexRef.current = null;
    promptDraftRef.current = "";
    runningRef.current = true;
    const myGeneration = (sendGenerationRef.current += 1);
    setRunning(true);
    setInput("");
    // Turns are tracked by stable id (not array index), so updaters stay pure and a stale generator from a stopped run can no longer corrupt a
    // new one.
    const userId = (turnIdRef.current += 1);
    const assistantId = (turnIdRef.current += 1);
    setTurns((prev) => [
      ...prev,
      { id: userId, role: "user", text: prompt },
      { id: assistantId, role: "assistant", text: "" },
    ]);
    await consume(session.stream(prompt, ASSISTANT_MODE), assistantId, myGeneration);
    setConversationId(session.conversationId);
  };

  /** Stop = ask the server to stop making the answer too (closing the panel does not). */
  const stop = () => {
    cancelledGenerationRef.current = sendGenerationRef.current;
    session.stop();
    runningRef.current = false;
    setRunning(false);
  };

  /** The saved messages of a conversation as transcript turns; an answer still being made is followed to its end. */
  const showConversation = async (id: string | null, messages: ChatMessage[] = []) => {
    cancelledGenerationRef.current = sendGenerationRef.current;       // whatever was being watched is not an error any more
    const myGeneration = (sendGenerationRef.current += 1);
    session.open(id);
    setConversationId(id);
    const restored: Turn[] = [];
    let pending: { turnId: number; messageId: string } | null = null;
    for (const message of messages) {
      const turnId = (turnIdRef.current += 1);
      if (message.role === "user") {
        restored.push({ id: turnId, role: "user", text: message.text });
        promptHistoryRef.current.push(message.text);
      } else if (message.status === "running") {
        restored.push({ id: turnId, role: "assistant", text: message.draft ?? "", status: message.progress ?? "Working…" });
        pending = { turnId, messageId: message.message_id };
      } else if (message.status === "done" && message.response) {
        restored.push({
          id: turnId, role: "assistant", text: finalTextOf(message.response),
          details: message.response.change_detection ?? undefined, notes: message.response.notes ?? undefined,
        });
      } else if (message.status !== "cancelled") {
        restored.push({ id: turnId, role: "error", text: message.error ?? "The answer could not be completed." });
      }
    }
    setTurns(restored);
    runningRef.current = Boolean(pending);
    setRunning(Boolean(pending));
    if (pending && id) await consume(session.follow(id, pending.messageId), pending.turnId, myGeneration);
  };

  const refreshConversations = async () => {
    try {
      setConversations(await listConversations());
    } catch {
      /* the list is a convenience: the chat itself still works */
    }
  };

  const openConversation = async (id: string) => {
    setHistoryOpen(false);
    if (id === conversationId) return;
    if (!(await confirmLeaveReview())) return;
    closeReview();
    try {
      const messages = await getMessages(id);
      promptHistoryRef.current = [];
      await showConversation(id, messages);
    } catch (error) {
      const errorId = (turnIdRef.current += 1);
      setTurns((prev) => [...prev, { id: errorId, role: "error", text: error instanceof Error ? error.message : String(error) }]);
    }
  };

  const removeConversation = async (id: string) => {
    setConfirmDeleteId(null);
    try {
      await deleteConversation(id);
    } catch {
      return;
    }
    if (id === conversationId) await newChat(true);
    void refreshConversations();
  };

  // A new chat leaves the old one saved in History (and an answer still being made keeps being made).
  const newChat = async (skipConfirm = false) => {
    if (!skipConfirm && !(await confirmLeaveReview())) return;
    setHistoryOpen(false);
    promptHistoryRef.current = [];
    await showConversation(null, []);
    closeReview();
  };

  // On open: bring back the user's latest chat from the database (its answer too, if one was still being made while the panel was closed).
  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const list = await listConversations(controller.signal);
        if (controller.signal.aborted) return;
        setConversations(list);
        const latest = list[0];
        if (!latest) return;
        const messages = await getMessages(latest.conversation_id, 0, controller.signal);
        if (controller.signal.aborted) return;
        promptHistoryRef.current = [];
        await showConversation(latest.conversation_id, messages);
      } catch {
        /* no saved chats yet, or the server is not reachable: start with an empty chat */
      }
    })();
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per mount.
  }, []);

  // "View imagery" on a details card: fly to the resolved AOI, then load
  // whatever the sidecar can find for it —
  //   1. before/after satellite imagery, resolved from the mosaic database by
  //      matching `location_name` + `pre_date`/`post_date` (the mosaic's own
  //      footprint, when found, reframes the camera more precisely than the
  //      change-detection area estimate);
  //   2. the change-area overlay: the GeoJSON polygon(s) the change-detection
  //      run produced, laid on top, or — when a run didn't produce one — the
  //      georeferenced change mask image as a fallback.
  // Each piece is independent and best-effort: a location not present in the
  // mosaic database, or a run with no GeoJSON, just means that piece is
  // skipped, not that the whole action fails.
  const viewChangeImagery = async (turnId: number, details: RagChangeDetection) => {
    setImageryLoadingTurnId(turnId);
    setImageryResult(null);
    // One viewer for every result (this answer, an alert link): it loads the change and cloud from the database straight away and the
    // pictures behind them, and offers the editor. A result that is no longer on disk is rebuilt from what the database holds.
    const fileId = details.file_id ?? (details.location_name && details.pre_date && details.post_date
      ? `${details.location_name.trim().replace(/\s+/g, "_")}_${details.pre_date}_${details.post_date}_mccanet` : null);
    try {
      if (!fileId) throw new Error("There is nothing to open for this answer.");
      if (!(await confirmLeaveReview())) return;
      await openReview({ kind: "output", fileId }, "assistant");
      const failed = getReview().phase === "error";
      setImageryResult({ turnId, message: failed ? (getReview().error ?? t("assistant.details.imageryNotFound")) : "Opened in Layers: the review and editor are at the top, the layers below." });
    } catch (error) {
      setImageryResult({ turnId, message: error instanceof Error ? error.message : t("assistant.details.imageryNotFound") });
    } finally {
      setImageryLoadingTurnId((current) => (current === turnId ? null : current));
      window.setTimeout(() => setImageryResult((current) => (current?.turnId === turnId ? null : current)), 6000);
    }
  };

  // Copy an assistant reply's markdown source to the clipboard, with a brief
  // checkmark confirmation.
  const copyReply = async (turnId: number, text: string) => {
    const copied = await copyTextToClipboard(text);
    if (!copied) {
      console.warn("Could not copy the assistant reply to the clipboard.");
      return;
    }
    setCopiedTurnId(turnId);
    window.setTimeout(() => {
      setCopiedTurnId((current) => (current === turnId ? null : current));
    }, 1500);
  };

  // Retry: resend the most recent user prompt, e.g. after a transient network
  // error. A no-op when nothing has been sent yet this session.
  const retryLastPrompt = () => {
    const lastPrompt = promptHistoryRef.current.at(-1);
    if (lastPrompt) void send(lastPrompt);
  };

  const onKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    // Plain Enter sends (the standard chat-input convention); Shift+Enter
    // (and Ctrl/Cmd+Enter, kept for muscle memory) inserts a newline instead.
    // isComposing guards an IME's own Enter-to-confirm-candidate keystroke
    // (e.g. typing Japanese/Chinese) from being swallowed as a send.
    if (event.key === "Enter" && !event.nativeEvent.isComposing) {
      if (event.shiftKey || event.metaKey || event.ctrlKey) return;
      event.preventDefault();
      void send();
      return;
    }

    if (
      (event.key !== "ArrowUp" && event.key !== "ArrowDown") ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.nativeEvent.isComposing
    ) {
      return;
    }

    const history = promptHistoryRef.current;
    if (history.length === 0) return;

    // The arrows still move the caret inside a draft: recall only from a
    // collapsed caret at the very start (Up) or very end (Down). A textarea
    // soft-wraps long text into several visual lines with no newline of its
    // own, so counting newlines would recall while the caret is still inside
    // the draft; the absolute edges are the only unambiguous test.
    const { selectionStart, selectionEnd, value } = event.currentTarget;
    if (selectionStart !== selectionEnd) return;
    if (event.key === "ArrowUp" && selectionStart !== 0) return;
    if (event.key === "ArrowDown" && selectionEnd !== value.length) return;

    const currentIndex = promptHistoryIndexRef.current;
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (currentIndex === null) {
        promptDraftRef.current = input;
        promptHistoryIndexRef.current = history.length - 1;
      } else {
        promptHistoryIndexRef.current = Math.max(0, currentIndex - 1);
      }
      setInput(history[promptHistoryIndexRef.current]);
      return;
    }

    if (currentIndex === null) return;
    event.preventDefault();
    if (currentIndex < history.length - 1) {
      promptHistoryIndexRef.current = currentIndex + 1;
      setInput(history[currentIndex + 1]);
    } else {
      promptHistoryIndexRef.current = null;
      setInput(promptDraftRef.current);
    }
  };

  // Drag the left edge to resize the panel width (the panel docks on the
  // right, so dragging left widens it). Mirrors the Python Console's former
  // height-resize: writes are throttled to one DOM mutation per frame and
  // committed to state on mouseup, and the panel-resize events let MapCanvas
  // pause pointer handling.
  const startResize = (event: ReactMouseEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    const startX = event.clientX;
    const startWidth = width;
    let nextWidth = startWidth;
    let frame: number | null = null;
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    window.dispatchEvent(new Event(PANEL_RESIZE_START_EVENT));

    const onMove = (moveEvent: MouseEvent) => {
      const available = Math.max(MIN_PANEL_WIDTH, window.innerWidth - 300);
      const maxWidth = Math.min(MAX_PANEL_WIDTH, available);
      nextWidth = Math.min(
        maxWidth,
        Math.max(MIN_PANEL_WIDTH, startWidth + startX - moveEvent.clientX),
      );
      if (frame !== null) return;
      frame = window.requestAnimationFrame(() => {
        frame = null;
        if (sectionRef.current) {
          sectionRef.current.style.width = `${nextWidth}px`;
        }
      });
    };

    const finish = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", finish);
      resizeCleanupRef.current = null;
      if (frame !== null) window.cancelAnimationFrame(frame);
      setWidth(nextWidth);
      window.dispatchEvent(new Event(PANEL_RESIZE_END_EVENT));
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
    };

    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", finish);
    resizeCleanupRef.current = finish;
  };

  return (
    <section
      ref={sectionRef}
      aria-label={t("assistant.title")}
      className="relative flex h-full min-h-0 max-w-full shrink-0 flex-col overflow-hidden border-s bg-card"
      style={{ width }}
    >
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={t("assistant.resize")}
        className="absolute -start-1 top-0 bottom-0 z-20 w-2 cursor-col-resize select-none border-s border-transparent hover:border-primary"
        onMouseDown={startResize}
      />
      <div className="flex items-center gap-2 border-b bg-gradient-to-b from-violet-500/[0.07] to-transparent px-3 py-2">
        <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-violet-500/10">
          {/* Same dark-mode fix as AssistantLauncherButton's copy of this
              icon -- a fixed dark-navy PNG silhouette, invisible against the
              panel's dark background in dark mode without this. */}
          <img src={assistantIcon} alt="" aria-hidden="true" className="h-4 w-4 object-contain dark:invert" />
        </div>
        <div className="flex flex-col leading-tight">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-foreground">
            {t("assistant.title")}
          </span>
          <ConnectionIndicator status={connection} />
        </div>
        {running ? (
          <span className="ms-2 flex items-center gap-1 text-xs text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" />
            {t("assistant.thinking")}
          </span>
        ) : null}
        <div className="ms-auto flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            title={t("assistant.history", "Chat history")}
            aria-label={t("assistant.history", "Chat history")}
            aria-expanded={historyOpen}
            onClick={() => { setHistoryOpen((v) => !v); void refreshConversations(); }}
          >
            <History className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            title={t("assistant.newChat", "New chat")}
            aria-label={t("assistant.newChat", "New chat")}
            onClick={() => void newChat()}
          >
            <Plus className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            title={t("assistant.close")}
            aria-label={t("assistant.close")}
            onClick={() => setAssistantOpen(false)}
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      </div>

      {historyOpen ? (
        <div className="max-h-64 overflow-auto border-b bg-card px-2 py-2 text-sm" data-testid="assistant-history">
          {conversations.length === 0 ? (
            <p className="px-2 py-3 text-center text-xs text-muted-foreground">{t("assistant.historyEmpty", "No saved chats yet.")}</p>
          ) : (
            <ul className="space-y-0.5">
              {conversations.map((c) => (
                <li key={c.conversation_id} className="group flex items-center gap-1">
                  <button
                    type="button"
                    className={cn(
                      "flex min-w-0 flex-1 flex-col rounded px-2 py-1.5 text-start hover:bg-accent",
                      c.conversation_id === conversationId && "bg-accent",
                    )}
                    onClick={() => void openConversation(c.conversation_id)}
                  >
                    <span className="truncate text-xs font-medium">{c.title}</span>
                    <span className="flex items-center gap-1 text-[10px] text-muted-foreground">
                      {c.running ? <Loader2 className="h-2.5 w-2.5 animate-spin" /> : null}
                      {c.updated_at ? new Date(c.updated_at).toLocaleString() : ""} · {c.message_count}
                    </span>
                  </button>
                  {confirmDeleteId === c.conversation_id ? (
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        type="button"
                        className="rounded bg-destructive px-1.5 py-0.5 text-[10px] font-medium text-destructive-foreground hover:bg-destructive/90"
                        onClick={() => void removeConversation(c.conversation_id)}
                      >
                        {t("common.delete", "Delete")}
                      </button>
                      <button
                        type="button"
                        className="rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-accent"
                        onClick={() => setConfirmDeleteId(null)}
                      >
                        {t("common.cancel", "Cancel")}
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="rounded p-1 text-muted-foreground opacity-0 hover:bg-destructive/10 hover:text-destructive focus:opacity-100 group-hover:opacity-100"
                      title={t("assistant.deleteChat", "Delete chat")}
                      aria-label={t("assistant.deleteChat", "Delete chat")}
                      onClick={() => setConfirmDeleteId(c.conversation_id)}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}

      <div ref={outputRef} className="min-h-0 flex-1 space-y-3 overflow-auto px-3 py-3 text-sm leading-relaxed">
        {turns.length === 0 ? (
          <div className="flex h-full min-h-40 flex-col items-center justify-center gap-2 px-6 text-center text-muted-foreground" data-testid="assistant-empty">
            <img src={assistantIcon} alt="" aria-hidden="true" className="h-8 w-8 object-contain opacity-60 dark:invert" />
            <p className="text-sm">Ask about what changed, where and when.</p>
          </div>
        ) : (
          turns.map((turn) => {
            if (turn.role === "error") {
              return (
                <div
                  key={turn.id}
                  className="flex items-start gap-1.5 rounded-md border border-destructive/30 bg-destructive/10 px-2.5 py-2 text-xs text-destructive"
                >
                  <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span className="flex-1">{turn.text}</span>
                  <button
                    type="button"
                    className="flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 font-medium hover:bg-destructive/15"
                    onClick={retryLastPrompt}
                    disabled={running}
                    title={t("assistant.retry")}
                  >
                    <RotateCcw className="h-3 w-3" />
                    {t("assistant.retry")}
                  </button>
                </div>
              );
            }
            if (turn.role === "user") {
              return (
                <div key={turn.id} className="flex flex-col items-end gap-0.5">
                  <span className="pe-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">
                    {t("assistant.query")}
                  </span>
                  <div className="max-w-[90%] whitespace-pre-wrap rounded-lg rounded-tr-sm border bg-muted/60 px-3 py-1.5 font-medium text-foreground">
                    {turn.text}
                  </div>
                </div>
              );
            }
            // Still streaming and no summary text yet: show the pipeline's
            // live status line instead of an empty bubble.
            if (!turn.text) {
              return (
                <div key={turn.id} className="flex flex-col items-start gap-0.5">
                  <span className="ps-1 flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-violet-600/80 dark:text-violet-400/80">
                    <Sparkles className="h-2.5 w-2.5" />
                    {t("assistant.analyzing")}
                  </span>
                  <div className="flex max-w-[90%] items-center gap-1.5 rounded-lg rounded-tl-sm border bg-card px-3 py-1.5 text-xs italic text-muted-foreground">
                    <Loader2 className="h-3 w-3 shrink-0 animate-spin" />
                    {turn.status ?? t("assistant.thinking")}
                  </div>
                </div>
              );
            }
            // A finished assistant reply: markdown (sanitized) plus a
            // structured change-detection card when the question resolved to
            // one.
            return (
              <div key={turn.id} className="group flex flex-col items-start gap-0.5">
                <span className="ps-1 flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-violet-600/80 dark:text-violet-400/80">
                  <Sparkles className="h-2.5 w-2.5" />
                  {t("assistant.response")}
                </span>
                <div className="max-w-[92%] rounded-lg rounded-tl-sm border bg-card px-3 py-2 shadow-sm">
                  <div
                    className={cn(
                      // `text-foreground` is deliberately a soft off-white in
                      // dark mode (not pure white, for eye comfort) -- reads
                      // as "greyish" for a reply that's the whole point of
                      // this panel, so bump it to full white/near-black here
                      // specifically rather than changing the shared
                      // --foreground token everywhere else in the app.
                      "text-neutral-900 dark:text-white",
                      "[&_p]:my-1 [&_p:first-child]:mt-0 [&_p:last-child]:mb-0",
                      "[&_ul]:my-1 [&_ul]:list-disc [&_ul]:ps-5",
                      "[&_ol]:my-1 [&_ol]:list-decimal [&_ol]:ps-5",
                      "[&_a]:text-primary [&_a]:underline",
                      "[&_code]:rounded [&_code]:bg-muted [&_code]:px-1 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-xs",
                      "[&_pre]:my-1 [&_pre]:overflow-auto [&_pre]:rounded [&_pre]:bg-muted [&_pre]:p-2",
                      "[&_pre_code]:bg-transparent [&_pre_code]:p-0",
                      "[&_table]:my-1 [&_table]:w-full [&_table]:border-collapse [&_table]:text-xs",
                      "[&_th]:border-b [&_th]:pb-1 [&_th]:pe-2 [&_th]:text-start [&_th]:font-semibold",
                      "[&_td]:border-b [&_td]:border-border/50 [&_td]:py-1 [&_td]:pe-2",
                    )}
                    dangerouslySetInnerHTML={{
                      __html: renderAssistantMarkdown(formatDatesInText(turn.text)),
                    }}
                  />
                  {turn.details
                    ? (() => {
                        const details = turn.details!;
                        const canView = boundsFromChangeDetection(details) != null || Boolean(details.file_id) || Boolean(details.location_name && details.pre_date && details.post_date);
                        return (
                          <ChangeDetectionCard
                            details={details}
                            onViewImagery={
                              canView ? () => void viewChangeImagery(turn.id, details) : undefined
                            }
                            loadingImagery={imageryLoadingTurnId === turn.id}
                            resultMessage={
                              imageryResult?.turnId === turn.id ? imageryResult.message : undefined
                            }
                          />
                        );
                      })()
                    : null}
                  {turn.status && running ? <div className="mt-2 flex items-center gap-1.5 text-xs italic text-muted-foreground" role="status"><Loader2 className="h-3 w-3 shrink-0 animate-spin" />{turn.status}</div> : null}
                  {turn.notes?.length ? <AnswerNotes notes={turn.notes} /> : null}
                  <button
                    type="button"
                    className="mt-1.5 flex items-center gap-1 rounded px-1 py-0.5 text-xs text-muted-foreground opacity-0 transition-opacity hover:bg-accent hover:text-foreground group-hover:opacity-100"
                    onClick={() => void copyReply(turn.id, turn.text)}
                    title={t("assistant.copy")}
                  >
                    {copiedTurnId === turn.id ? (
                      <>
                        <Check className="h-3 w-3" />
                        {t("assistant.copied")}
                      </>
                    ) : (
                      <>
                        <Copy className="h-3 w-3" />
                        {t("assistant.copy")}
                      </>
                    )}
                  </button>
                </div>
              </div>
            );
          })
        )}
      </div>

      <div className="relative z-10 shrink-0 border-t bg-card p-2">
        {assignedSectors ? (
          <p className="mb-1.5 px-1 text-[11px] leading-snug text-muted-foreground" data-testid="assistant-scope">
            {assignedSectors.length
              ? <>Ask about your assigned {assignedSectors.length === 1 ? "sector" : "sectors"}: <span className="font-medium text-foreground">{assignedSectors.slice(0, 6).join(", ")}{assignedSectors.length > 6 ? ` and ${assignedSectors.length - 6} more` : ""}</span>.</>
              : "No sectors are assigned to your account yet. Ask an administrator."}
          </p>
        ) : null}
        <div className="flex items-end gap-1.5 rounded-2xl border bg-background px-2 py-1.5 shadow-sm transition-shadow focus-within:border-ring focus-within:ring-1 focus-within:ring-ring">
          <Textarea
            ref={inputRef}
            value={input}
            onChange={(event) => {
              setInput(event.target.value);
              if (promptHistoryIndexRef.current === null) {
                promptDraftRef.current = event.target.value;
              }
            }}
            onKeyDown={onKeyDown}
            placeholder={t("assistant.placeholder")}
            spellCheck
            rows={1}
            className="min-h-[1.75rem] flex-1 resize-none border-0 bg-transparent px-1 py-0.5 shadow-none focus-visible:ring-0"
          />
          {running ? (
            <Button
              size="sm"
              variant="outline"
              className="shrink-0"
              onClick={stop}
              title={t("assistant.stop")}
            >
              <Square className="me-1 h-4 w-4" />
              {t("assistant.stop")}
            </Button>
          ) : (
            <Button
              size="icon"
              className="h-8 w-8 shrink-0 rounded-full"
              onClick={() => void send()}
              disabled={!input.trim()}
              title={t("assistant.sendHint")}
              aria-label={t("assistant.sendHint")}
            >
              <Send className="h-4 w-4" />
            </Button>
          )}
        </div>
      </div>
    </section>
  );
}
