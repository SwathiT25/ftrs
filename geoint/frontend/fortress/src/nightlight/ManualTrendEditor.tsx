/**
 * Manual / Fallback Trend Editor: available at every location (regions, drawn AOIs, and picked pixels)
 * when altimetry / external ground-truth reference data is absent.
 */
import { useEffect, useState } from "react";
import { Plus, RotateCcw, Save, Trash2 } from "lucide-react";
import { Badge, ErrorNote } from "@app/admin/ui";
import { deleteManualTrend, fetchManualTrend, saveManualTrend, type ManualTrend, type ManualTrendPoint } from "./api";
import { DateInput } from "../components/DateInput";
import { dayText } from "./logic";

export function ManualTrendEditor({
  targetKey,
  label,
  defaultDate,
  defaultBaseline,
  onChange,
}: {
  targetKey: string;
  label: string;
  defaultDate: string;
  defaultBaseline: number | null;
  onChange: (trend: ManualTrend | null) => void;
}) {
  const [baseline, setBaseline] = useState<string>(defaultBaseline !== null ? defaultBaseline.toFixed(2) : "");
  const [slope, setSlope] = useState<string>("0");
  const [notes, setNotes] = useState("");
  const [points, setPoints] = useState<ManualTrendPoint[]>([]);
  const [ptDate, setPtDate] = useState(defaultDate);
  const [ptVal, setPtVal] = useState("");
  const [ptNote, setPtNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [savedNotice, setSavedNotice] = useState("");

  useEffect(() => {
    let live = true;
    setSavedNotice("");
    setError(null);
    fetchManualTrend(targetKey)
      .then((t) => {
        if (!live) return;
        if (t) {
          setBaseline(t.baseline_nw !== null ? String(t.baseline_nw) : "");
          setSlope(String(t.slope_nw_per_day ?? 0));
          setNotes(t.notes || "");
          setPoints(t.points || []);
          onChange(t);
        } else {
          setBaseline(defaultBaseline !== null ? defaultBaseline.toFixed(2) : "");
          setSlope("0");
          setNotes("");
          setPoints([]);
          onChange(null);
        }
      })
      .catch(() => {
        if (live) onChange(null);
      });
    return () => {
      live = false;
    };
  }, [targetKey]);                                                               // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!ptDate && defaultDate) setPtDate(defaultDate);
  }, [defaultDate, ptDate]);

  const emitPreview = (nextBase: string, nextSlope: string, nextPts: ManualTrendPoint[]) => {
    const b = nextBase.trim() === "" ? null : Number(nextBase);
    const s = Number(nextSlope) || 0;
    onChange({
      target_key: targetKey,
      label,
      baseline_nw: Number.isFinite(b) ? b : null,
      slope_nw_per_day: s,
      altimetry_status: "absent",
      points: nextPts,
      notes,
    });
  };

  const addPoint = () => {
    const v = Number(ptVal);
    if (!ptDate || !Number.isFinite(v) || v < 0) return;
    const next = [...points.filter((p) => p.date !== ptDate), { date: ptDate, value: v, note: ptNote.trim() }].sort((a, b) => a.date.localeCompare(b.date));
    setPoints(next);
    setPtVal("");
    setPtNote("");
    emitPreview(baseline, slope, next);
  };

  const removePoint = (date: string) => {
    const next = points.filter((p) => p.date !== date);
    setPoints(next);
    emitPreview(baseline, slope, next);
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    setSavedNotice("");
    try {
      const b = baseline.trim() === "" ? null : Number(baseline);
      const saved = await saveManualTrend({
        target_key: targetKey,
        label,
        baseline_nw: b !== null && Number.isFinite(b) ? b : null,
        slope_nw_per_day: Number(slope) || 0,
        altimetry_status: "absent",
        points,
        notes,
      });
      onChange(saved);
      setSavedNotice("Saved manual trend.");
    } catch (e) {
      setError(e);
    } finally {
      setSaving(false);
    }
  };

  const reset = async () => {
    setSaving(true);
    setError(null);
    setSavedNotice("");
    try {
      await deleteManualTrend(targetKey);
      setBaseline("");
      setSlope("0");
      setNotes("");
      setPoints([]);
      onChange(null);
      setSavedNotice("Cleared manual trend.");
    } catch (e) {
      setError(e);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-2.5 rounded-xl border border-border bg-card p-3 text-xs shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="font-semibold">Manual trend & adjustment</h4>
          <p className="text-[11px] text-muted-foreground">When altimetry / reference telemetry is absent, set or adjust a manual trend for this location.</p>
        </div>
        <Badge tone="warn" icon={false}>Altimetry absent · Manual enabled</Badge>
      </div>
      <ErrorNote error={error} />
      <div className="grid grid-cols-2 gap-2">
        <label className="block space-y-1">
          <span className="text-[11px] text-muted-foreground">Manual baseline (nW/cm²/sr)</span>
          <input
            type="number"
            step="0.1"
            min="0"
            value={baseline}
            onChange={(e) => {
              setBaseline(e.target.value);
              emitPreview(e.target.value, slope, points);
            }}
            placeholder="e.g. 12.5"
            className="h-7 w-full rounded-md border border-input bg-background px-2 text-xs tabular-nums"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-[11px] text-muted-foreground">Trend slope (nW / day)</span>
          <input
            type="number"
            step="0.05"
            value={slope}
            onChange={(e) => {
              setSlope(e.target.value);
              emitPreview(baseline, e.target.value, points);
            }}
            className="h-7 w-full rounded-md border border-input bg-background px-2 text-xs tabular-nums"
          />
        </label>
      </div>
      <div className="space-y-1.5 rounded-md border border-border/70 bg-background/50 p-2">
        <p className="text-[11px] font-medium text-muted-foreground">Add manual point override</p>
        <div className="grid grid-cols-[1fr_80px_auto] items-center gap-1.5">
          <DateInput aria-label="Manual point date" value={ptDate} onChange={setPtDate} />
          <input
            type="number"
            step="0.1"
            min="0"
            value={ptVal}
            onChange={(e) => setPtVal(e.target.value)}
            placeholder="nW"
            aria-label="Manual point radiance"
            className="h-7 rounded-md border border-input bg-background px-2 text-xs tabular-nums"
          />
          <button
            type="button"
            onClick={addPoint}
            disabled={!ptDate || ptVal === ""}
            className="inline-flex h-7 items-center gap-1 rounded-md border border-input bg-background px-2 text-xs font-medium hover:bg-accent disabled:opacity-50"
          >
            <Plus className="h-3 w-3" aria-hidden="true" />Add
          </button>
        </div>
        {points.length > 0 && (
          <ul className="max-h-24 space-y-1 overflow-auto pt-1">
            {points.map((p) => (
              <li key={p.date} className="flex items-center justify-between gap-2 rounded bg-muted/40 px-2 py-0.5 text-[11px]">
                <span className="tabular-nums">{dayText(p.date)}</span>
                <span className="font-medium tabular-nums text-cyan-400">{p.value.toFixed(2)} nW</span>
                <button type="button" onClick={() => removePoint(p.date)} aria-label={`Remove ${p.date}`} className="text-muted-foreground hover:text-destructive">
                  <Trash2 className="h-3 w-3" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="flex items-center justify-between gap-2">
        <button type="button" onClick={() => void reset()} disabled={saving} className="inline-flex h-7 items-center gap-1 rounded-md border border-input bg-background px-2.5 text-xs hover:bg-muted disabled:opacity-50">
          <RotateCcw className="h-3 w-3" aria-hidden="true" />Reset
        </button>
        {savedNotice && <span className="text-[11px] text-emerald-400">{savedNotice}</span>}
        <button type="button" onClick={() => void save()} disabled={saving} className="inline-flex h-7 items-center gap-1 rounded-md bg-primary px-2.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50">
          <Save className="h-3 w-3" aria-hidden="true" />{saving ? "Saving…" : "Save manual trend"}
        </button>
      </div>
    </div>
  );
}
