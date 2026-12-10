import React, { useEffect, useRef, useState } from "react";
import { IconButton, InputAdornment, TextField } from "@mui/material";
import CalendarTodayRoundedIcon from "@mui/icons-material/CalendarTodayRounded";

/** Convert YYYY-MM-DD -> dd/mm/yyyy */
export function isoToDdMmYyyy(iso: string | null | undefined): string {
    if (!iso) return "";
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso.trim());
    if (!m) return iso;
    return `${m[3]}/${m[2]}/${m[1]}`;
}

/** Convert dd/mm/yyyy -> YYYY-MM-DD (returns "" if invalid) */
export function ddMmYyyyToIso(display: string): string {
    const clean = display.trim();
    if (!clean) return "";
    const m = /^(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{4})$/.exec(clean);
    if (!m) return "";
    const dd = Number(m[1]);
    const mm = Number(m[2]);
    const yyyy = Number(m[3]);
    if (mm < 1 || mm > 12 || dd < 1 || dd > 31 || yyyy < 1900 || yyyy > 2100) return "";
    const d = new Date(Date.UTC(yyyy, mm - 1, dd));
    if (d.getUTCFullYear() !== yyyy || d.getUTCMonth() + 1 !== mm || d.getUTCDate() !== dd) return "";
    return `${String(yyyy).padStart(4, "0")}-${String(mm).padStart(2, "0")}-${String(dd).padStart(2, "0")}`;
}

export interface DateInputDDMMYYYYProps {
    /** ISO date string YYYY-MM-DD (or "") */
    value: string;
    /** Emits ISO date string YYYY-MM-DD (or "") */
    onChange: (isoValue: string) => void;
    max?: string;
    min?: string;
    placeholder?: string;
    variant?: "mui" | "explore";
    className?: string;
    style?: React.CSSProperties;
    sx?: any;
    fullWidth?: boolean;
    "aria-label"?: string;
}

export const DateInputDDMMYYYY: React.FC<DateInputDDMMYYYYProps> = ({
    value,
    onChange,
    max,
    min,
    placeholder = "dd/mm/yyyy",
    variant = "mui",
    className,
    style,
    sx,
    fullWidth = false,
    "aria-label": ariaLabel,
}) => {
    const [textVal, setTextVal] = useState<string>(() => isoToDdMmYyyy(value));
    const nativeInputRef = useRef<HTMLInputElement | null>(null);

    useEffect(() => {
        setTextVal(isoToDdMmYyyy(value));
    }, [value]);

    const handleTextChange = (raw: string) => {
        setTextVal(raw);
        if (!raw.trim()) {
            onChange("");
            return;
        }
        const iso = ddMmYyyyToIso(raw);
        if (iso) {
            if (max && iso > max) return;
            if (min && iso < min) return;
            onChange(iso);
        }
    };

    const handleBlur = () => {
        if (!textVal.trim()) {
            onChange("");
            return;
        }
        const iso = ddMmYyyyToIso(textVal);
        if (iso) {
            const clamped = max && iso > max ? max : min && iso < min ? min : iso;
            onChange(clamped);
            setTextVal(isoToDdMmYyyy(clamped));
        } else {
            setTextVal(isoToDdMmYyyy(value));
        }
    };

    const openPicker = () => {
        const el = nativeInputRef.current;
        if (!el) return;
        try {
            if (typeof el.showPicker === "function") {
                el.showPicker();
            } else {
                el.focus();
                el.click();
            }
        } catch {
            el.focus();
            el.click();
        }
    };

    const hiddenNativePicker = (
        <input
            ref={nativeInputRef}
            type="date"
            value={value || ""}
            max={max}
            min={min}
            tabIndex={-1}
            aria-hidden="true"
            onChange={(e) => {
                const nextIso = e.target.value;
                onChange(nextIso);
                setTextVal(isoToDdMmYyyy(nextIso));
            }}
            style={{
                position: "absolute",
                opacity: 0,
                pointerEvents: "none",
                width: 0,
                height: 0,
                bottom: 0,
                left: 0,
            }}
        />
    );

    if (variant === "explore") {
        return (
            <span
                style={{
                    position: "relative",
                    display: "inline-flex",
                    alignItems: "center",
                    ...(style || {}),
                }}
            >
                <input
                    type="text"
                    className={className || "ex-date"}
                    value={textVal}
                    placeholder={placeholder}
                    aria-label={ariaLabel}
                    maxLength={10}
                    onChange={(e) => handleTextChange(e.target.value)}
                    onBlur={handleBlur}
                    style={{
                        paddingRight: "26px",
                        width: "126px",
                    }}
                />
                <button
                    type="button"
                    onClick={openPicker}
                    title="Select date (dd/mm/yyyy)"
                    style={{
                        position: "absolute",
                        right: "5px",
                        background: "transparent",
                        border: "none",
                        color: "#94a3b8",
                        cursor: "pointer",
                        padding: 0,
                        display: "inline-flex",
                        alignItems: "center",
                    }}
                >
                    <CalendarTodayRoundedIcon sx={{ fontSize: 14 }} />
                </button>
                {hiddenNativePicker}
            </span>
        );
    }

    return (
        <div style={{ position: "relative", width: fullWidth ? "100%" : undefined, display: fullWidth ? "block" : "inline-block" }}>
            <TextField
                size="small"
                fullWidth={fullWidth}
                value={textVal}
                placeholder={placeholder}
                onChange={(e) => handleTextChange(e.target.value)}
                onBlur={handleBlur}
                sx={sx}
                slotProps={{
                    htmlInput: { maxLength: 10, "aria-label": ariaLabel },
                    input: {
                        endAdornment: (
                            <InputAdornment position="end">
                                <IconButton
                                    size="small"
                                    edge="end"
                                    onClick={openPicker}
                                    title="Select date (dd/mm/yyyy)"
                                    sx={{ color: "#94a3b8", p: 0.4 }}
                                >
                                    <CalendarTodayRoundedIcon sx={{ fontSize: 16 }} />
                                </IconButton>
                            </InputAdornment>
                        ),
                    },
                }}
            />
            {hiddenNativePicker}
        </div>
    );
};

export default DateInputDDMMYYYY;
