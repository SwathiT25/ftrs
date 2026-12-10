import { useEffect, useRef, useState } from "react";
import { Input, cn } from "@geoint/ui";
import { CalendarDays } from "lucide-react";
import { formatDate, formatLocalDateTimeValue, maskDateInput, maskDateTimeInput, parseDate, parseLocalDateTime } from "@app/lib/date-format";

interface CommonProps {
  id?: string;
  disabled?: boolean;
  className?: string;
  required?: boolean;
  "aria-label"?: string;
  "aria-describedby"?: string;
}

/**
 * A date field that reads and types dd-mm-yyyy (or accepts pasted yyyy-mm-dd ISO dates).
 * The value passed in and out is ISO (yyyy-mm-dd).
 * The calendar button directly overlays a native HTML5 date input for 100% reliable cross-browser
 * and cross-origin iframe support without relying on restricted showPicker() APIs.
 */
export function DateInput({ value, onChange, min, max, ...rest }: CommonProps & { value: string; onChange: (iso: string) => void; min?: string; max?: string }) {
  const [text, setText] = useState(() => formatDate(value));
  const [bad, setBad] = useState(false);
  const lastPropagatedValue = useRef<string>(value);

  // Sync internal text only when the external value prop actually changes
  useEffect(() => {
    if (value !== lastPropagatedValue.current) {
      lastPropagatedValue.current = value;
      setText(formatDate(value));
      setBad(false);
    }
  }, [value]);

  const type = (raw: string) => {
    const masked = maskDateInput(raw);
    setText(masked);
    if (masked === "") {
      setBad(false);
      lastPropagatedValue.current = "";
      onChange("");
      return;
    }
    const iso = parseDate(masked);
    setBad(/^\d{1,2}-\d{1,2}-\d{4}$/.test(masked) && !iso);
    if (iso && iso !== lastPropagatedValue.current) {
      lastPropagatedValue.current = iso;
      onChange(iso);
    }
  };

  const handleNativePicker = (nativeVal: string) => {
    setBad(false);
    setText(formatDate(nativeVal));
    lastPropagatedValue.current = nativeVal;
    onChange(nativeVal);
  };

  return (
    <div className={cn("relative inline-flex items-center w-full", rest.className)}>
      <Input
        id={rest.id}
        type="text"
        inputMode="numeric"
        autoComplete="off"
        placeholder="dd-mm-yyyy"
        maxLength={10}
        value={text}
        disabled={rest.disabled}
        required={rest.required}
        aria-label={rest["aria-label"]}
        aria-describedby={rest["aria-describedby"]}
        aria-invalid={bad || undefined}
        className="pe-9 tabular-nums w-full"
        onChange={(e) => type(e.target.value)}
        onBlur={() => {
          const parsed = parseDate(text);
          if (parsed) {
            setText(formatDate(parsed));
            setBad(false);
            if (parsed !== lastPropagatedValue.current) {
              lastPropagatedValue.current = parsed;
              onChange(parsed);
            }
          } else if (text === "") {
            setBad(false);
            if (lastPropagatedValue.current !== "") {
              lastPropagatedValue.current = "";
              onChange("");
            }
          } else {
            setText(formatDate(value));
            setBad(false);
          }
        }}
      />
      <div className="absolute inset-y-0 end-0 flex items-center justify-center w-9">
        <button
          type="button"
          tabIndex={-1}
          disabled={rest.disabled}
          aria-label="Pick from a calendar"
          title="Calendar"
          className="pointer-events-none flex h-full w-full items-center justify-center text-muted-foreground hover:text-foreground disabled:opacity-50"
        >
          <CalendarDays className="h-4 w-4" aria-hidden="true" />
        </button>
        <input
          type="date"
          tabIndex={-1}
          aria-label={rest["aria-label"] ? `${rest["aria-label"]} calendar picker` : "Pick date"}
          value={value || ""}
          min={min}
          max={max}
          disabled={rest.disabled}
          className="absolute inset-0 h-full w-full opacity-0 cursor-pointer disabled:cursor-not-allowed [&::-webkit-calendar-picker-indicator]:absolute [&::-webkit-calendar-picker-indicator]:inset-0 [&::-webkit-calendar-picker-indicator]:h-full [&::-webkit-calendar-picker-indicator]:w-full [&::-webkit-calendar-picker-indicator]:m-0 [&::-webkit-calendar-picker-indicator]:p-0 [&::-webkit-calendar-picker-indicator]:cursor-pointer"
          onChange={(e) => handleNativePicker(e.target.value)}
          onClick={(e) => {
            try {
              if (typeof (e.currentTarget as any).showPicker === "function") {
                (e.currentTarget as any).showPicker();
              }
            } catch {
              // Native picker opens directly from the click event
            }
          }}
        />
      </div>
    </div>
  );
}

/** The same for a date with a time (`yyyy-mm-ddThh:mm`), typed as dd-mm-yyyy hh:mm. */
export function DateTimeInput({ value, onChange, ...rest }: CommonProps & { value: string; onChange: (local: string) => void }) {
  const [text, setText] = useState(() => formatLocalDateTimeValue(value));
  const [bad, setBad] = useState(false);
  const lastPropagatedValue = useRef<string>(value);

  useEffect(() => {
    if (value !== lastPropagatedValue.current) {
      lastPropagatedValue.current = value;
      setText(formatLocalDateTimeValue(value));
      setBad(false);
    }
  }, [value]);

  const type = (raw: string) => {
    const masked = maskDateTimeInput(raw);
    setText(masked);
    if (masked === "") {
      setBad(false);
      lastPropagatedValue.current = "";
      onChange("");
      return;
    }
    const local = parseLocalDateTime(masked);
    setBad(/^\d{1,2}-\d{1,2}-\d{4} \d{1,2}:\d{2}$/.test(masked) && !local);
    if (local && local !== lastPropagatedValue.current) {
      lastPropagatedValue.current = local;
      onChange(local);
    }
  };

  const handleNativePicker = (nativeVal: string) => {
    setBad(false);
    setText(formatLocalDateTimeValue(nativeVal));
    lastPropagatedValue.current = nativeVal;
    onChange(nativeVal);
  };

  return (
    <div className={cn("relative inline-flex items-center w-full", rest.className)}>
      <Input
        id={rest.id}
        type="text"
        inputMode="numeric"
        autoComplete="off"
        placeholder="dd-mm-yyyy hh:mm"
        maxLength={16}
        value={text}
        disabled={rest.disabled}
        required={rest.required}
        aria-label={rest["aria-label"]}
        aria-describedby={rest["aria-describedby"]}
        aria-invalid={bad || undefined}
        className="pe-9 tabular-nums w-full"
        onChange={(e) => type(e.target.value)}
        onBlur={() => {
          const parsed = parseLocalDateTime(text);
          if (parsed) {
            setText(formatLocalDateTimeValue(parsed));
            setBad(false);
            if (parsed !== lastPropagatedValue.current) {
              lastPropagatedValue.current = parsed;
              onChange(parsed);
            }
          } else if (text === "") {
            setBad(false);
            if (lastPropagatedValue.current !== "") {
              lastPropagatedValue.current = "";
              onChange("");
            }
          } else {
            setText(formatLocalDateTimeValue(value));
            setBad(false);
          }
        }}
      />
      <div className="absolute inset-y-0 end-0 flex items-center justify-center w-9">
        <button
          type="button"
          tabIndex={-1}
          disabled={rest.disabled}
          aria-label="Pick from a calendar"
          title="Calendar"
          className="pointer-events-none flex h-full w-full items-center justify-center text-muted-foreground hover:text-foreground disabled:opacity-50"
        >
          <CalendarDays className="h-4 w-4" aria-hidden="true" />
        </button>
        <input
          type="datetime-local"
          tabIndex={-1}
          aria-label={rest["aria-label"] ? `${rest["aria-label"]} calendar picker` : "Pick date and time"}
          value={value || ""}
          disabled={rest.disabled}
          className="absolute inset-0 h-full w-full opacity-0 cursor-pointer disabled:cursor-not-allowed [&::-webkit-calendar-picker-indicator]:absolute [&::-webkit-calendar-picker-indicator]:inset-0 [&::-webkit-calendar-picker-indicator]:h-full [&::-webkit-calendar-picker-indicator]:w-full [&::-webkit-calendar-picker-indicator]:m-0 [&::-webkit-calendar-picker-indicator]:p-0 [&::-webkit-calendar-picker-indicator]:cursor-pointer"
          onChange={(e) => handleNativePicker(e.target.value)}
          onClick={(e) => {
            try {
              if (typeof (e.currentTarget as any).showPicker === "function") {
                (e.currentTarget as any).showPicker();
              }
            } catch {
              // Native picker opens directly from the click event
            }
          }}
        />
      </div>
    </div>
  );
}

export { formatDate, formatLocalDateTimeValue, maskDateInput, maskDateTimeInput, parseDate, parseLocalDateTime };
