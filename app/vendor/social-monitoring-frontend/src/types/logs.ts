export interface LogEvent {

    timestamp: string | null;

    date: string | null;

    time: string | null;

    hour: number | null;

    minute: number | null;

    level: string;

    message: string;

    error_type?: string | null;

    friendly_message: string | null;

    traceback: string | null;

    // Populated by the newer "dedicated parser" platforms (Mastodon,
    // TikTok, Twitter) instead of error_type/friendly_message/traceback --
    // the older structured-error-block parsers (Facebook/Instagram/etc.)
    // never set these, hence optional.
    event_type?: string | null;

    details?: Record<string, unknown> | null;

}


export interface LogResponse {

    pipeline: string;

    total_events: number;

    returned_events: number;

    is_truncated: boolean;

    page: number;

    page_size: number;

    total_pages: number;

    events: LogEvent[];

}

export interface LogMonth {

    value: string;

    label: string;

}

export interface LogYear {

    year: string;

    months: LogMonth[];

}

export interface LogMetadata {

    years: LogYear[];

    pipelines: {

        value: string;

        label: string;

    }[];

}