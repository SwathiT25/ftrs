/**
 * Every date/time the UI shows goes through this module so it is always
 * Indian Standard Time (UTC+05:30, no DST) and always day-first:
 *   dd/mm/yyyy            formatDate
 *   dd/mm/yyyy HH:mm:ss   formatDateTime   (24-hour clock)
 *   HH:mm                 formatTime
 *
 * Fixed-offset arithmetic is used instead of Intl so the result does not
 * depend on the viewer's browser time zone or locale.
 *
 * Why a "clock" argument exists: the API returns timestamps in a few
 * different ways, and the scrapers don't agree on what a time-zone-less value
 * means (see backend/services/notification_service.py TIMESTAMP_MODES). A
 * value that carries an offset ("...Z", "+00:00", "+05:30") is an exact
 * instant and is simply converted. A value WITHOUT an offset is read as:
 *   "ist"        IST wall-clock (scraper host's local time)  - the default
 *   "utc"        real UTC
 *   "ist_as_utc" the value is IST wall-clock even though it is labelled UTC
 *                (Pinterest's timestamptz columns); the label is ignored
 */

export type DateClock = "ist" | "utc" | "ist_as_utc";

export type DateInput = string | number | Date | null | undefined;

const IST_OFFSET_MS = 330 * 60 * 1000;

/** How each platform's run-table timestamps must be read. */
export const PLATFORM_CLOCK: Record<string, DateClock> = {
    youtube: "ist",
    linkedin: "ist",
    snapchat: "ist",
    instagram: "ist",
    facebook: "ist",
    tiktok: "ist",
    truthsocial: "ist",
    "baidu-tieba": "ist",
    "baidu-video": "ist",
    // The Baidu Image scraper has written real UTC since ~2026-10-24.
    "baidu-image": "utc",
    pinterest: "ist_as_utc",
    whatsapp: "utc",
    mastodon: "utc",
    telegram: "utc",
    reddit: "utc",
    twitter: "utc",
    // discord_pipeline_run is a naive column written in scraper-host (IST) time;
    // weibo_pipeline_runs is timestamptz but holds IST wall-clock (built from the
    // scraper log, like Pinterest); chirpwire_pipeline_runs holds real instants.
    discord: "ist",
    weibo: "ist_as_utc",
    chirpwire: "utc",
};

const ISO =
    /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?)?\s*(Z|[+-]\d{2}(?::?\d{2})?)?$/i;

/** Parses an API timestamp into the exact instant it represents. */
export function parseTimestamp(
    value: DateInput,
    clock: DateClock = "ist",
): Date | null {
    if (value === null || value === undefined || value === "") return null;

    if (value instanceof Date) {
        return Number.isNaN(value.getTime()) ? null : value;
    }

    if (typeof value === "number") {
        const d = new Date(value);
        return Number.isNaN(d.getTime()) ? null : d;
    }

    const match = ISO.exec(String(value).trim());

    if (!match) {
        const d = new Date(String(value));
        return Number.isNaN(d.getTime()) ? null : d;
    }

    const [, y, mo, d, h = "0", mi = "0", s = "0", frac = "0", tz] = match;

    const wall = Date.UTC(
        Number(y),
        Number(mo) - 1,
        Number(d),
        Number(h),
        Number(mi),
        Number(s),
        Math.round(Number(`0.${frac}`) * 1000),
    );

    if (tz && clock !== "ist_as_utc") {
        if (tz.toUpperCase() === "Z") return new Date(wall);

        const digits = tz.slice(1).replace(":", "");
        const minutes =
            Number(digits.slice(0, 2)) * 60 + Number(digits.slice(2) || 0);

        return new Date(wall - (tz[0] === "-" ? -minutes : minutes) * 60000);
    }

    // No usable offset: the digits are wall-clock in the stated clock.
    return new Date(clock === "utc" ? wall : wall - IST_OFFSET_MS);
}

export interface IstParts {
    year: number;
    month: number; // 1-12
    day: number;
    hour: number;
    minute: number;
    second: number;
}

/** Calendar fields of an instant, as seen in IST. */
export function istParts(date: Date): IstParts {
    const t = new Date(date.getTime() + IST_OFFSET_MS);

    return {
        year: t.getUTCFullYear(),
        month: t.getUTCMonth() + 1,
        day: t.getUTCDate(),
        hour: t.getUTCHours(),
        minute: t.getUTCMinutes(),
        second: t.getUTCSeconds(),
    };
}

/** Current moment in IST. */
export function istNow(): IstParts {
    return istParts(new Date());
}

const pad = (n: number) => String(n).padStart(2, "0");

const dateText = (p: IstParts) => `${pad(p.day)}/${pad(p.month)}/${p.year}`;

const clockText = (p: IstParts, seconds: boolean) =>
    `${pad(p.hour)}:${pad(p.minute)}${seconds ? `:${pad(p.second)}` : ""}`;

function format(
    value: DateInput,
    clock: DateClock,
    empty: string,
    render: (p: IstParts) => string,
): string {
    if (value === null || value === undefined || value === "") return empty;

    const date = parseTimestamp(value, clock);

    // Unparseable: show what we were given rather than "Invalid Date".
    return date ? render(istParts(date)) : String(value);
}

/** dd/mm/yyyy HH:mm:ss (IST) */
export function formatDateTime(
    value: DateInput,
    clock: DateClock = "ist",
    empty = "-",
): string {
    return format(value, clock, empty, (p) => `${dateText(p)} ${clockText(p, true)}`);
}

/** dd/mm/yyyy (IST) */
export function formatDate(
    value: DateInput,
    clock: DateClock = "ist",
    empty = "-",
): string {
    return format(value, clock, empty, dateText);
}

/** HH:mm (IST) */
export function formatTime(
    value: DateInput,
    clock: DateClock = "ist",
    empty = "-",
): string {
    return format(value, clock, empty, (p) => clockText(p, false));
}

/** dd/mm (IST), for compact chart axes */
export function formatDayMonth(
    value: DateInput,
    clock: DateClock = "ist",
    empty = "-",
): string {
    return format(value, clock, empty, (p) => `${pad(p.day)}/${pad(p.month)}`);
}

/** mm/yyyy (IST), for monthly chart axes */
export function formatMonthYear(
    value: DateInput,
    clock: DateClock = "ist",
    empty = "-",
): string {
    return format(value, clock, empty, (p) => `${pad(p.month)}/${p.year}`);
}
