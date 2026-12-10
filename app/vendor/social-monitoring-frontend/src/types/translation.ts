// types/translation.ts
// TypeScript interfaces matching the translation pipeline statistics API responses.

export interface TranslationStats {
    total_rows_translated: number;
    total_characters: number;
    total_words: number;
    avg_latency_ms: number;
    success_count: number;
    failed_count: number;
    success_rate: number;   // 0-100
    last_run: string | null; // ISO timestamp or null
}

export interface LanguageBreakdownItem {
    source_language: string;
    row_count: number;
}

export interface TranslationLogEntry {
    id: number;
    created_at: string | null;
    table_name: string | null;
    source_language: string | null;
    target_language: string;
    rows_translated: number;
    characters_count: number;
    words_count: number;
    latency_ms: number;
    status: string;
    error_message: string | null;
}

export interface DailyTrendEntry {
    date: string;       // YYYY-MM-DD
    rows_translated: number;
    characters_count: number;
    words_count: number;
}