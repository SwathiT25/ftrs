export type PipelineStatusColor = "success" | "warning" | "info" | "error";

// Platforms that use external APIs, paid subscriptions, or token allowances
export const API_SUBSCRIPTION_PLATFORMS = new Set<string>([
    "facebook",
    "twitter",
    "reddit",
    "tiktok",
    "baidu",
    "baidu-tieba",
    "baidu-video",
    "baidu-image",
    "weibo",
    "truecaller",
]);

export function isLimitError(message?: string | null, platform?: string | null): boolean {
    if (!message) return false;

    // If platform is provided, only treat limit errors as Red if the platform uses APIs/Subscriptions
    if (platform) {
        const p = platform.toLowerCase();
        const isApiPlatform = Array.from(API_SUBSCRIPTION_PLATFORMS).some(apiP => p.includes(apiP));
        if (!isApiPlatform) {
            return false;
        }
    }

    const lower = message.toLowerCase();
    return (
        lower.includes("limit") ||
        lower.includes("quota") ||
        lower.includes("allowance") ||
        lower.includes("credit") ||
        lower.includes("exhausted") ||
        lower.includes("exceeded") ||
        lower.includes("429") ||
        lower.includes("402") ||
        lower.includes("403") ||
        lower.includes("495") ||
        lower.includes("subscription") ||
        lower.includes("throttled") ||
        lower.includes("too many requests") ||
        lower.includes("maximum requests") ||
        lower.includes("recorded error")
    );
}

export function getLimitBadgeLabel(message?: string | null): string | null {
    if (!message) return null;
    const lower = message.toLowerCase();
    if (lower.includes("daily") || lower.includes("allowance") || lower.includes("495") || lower.includes("today")) return "Daily Limit";
    if (lower.includes("monthly") || lower.includes("spend") || lower.includes("credit") || lower.includes("402")) return "Monthly / Credit Limit";
    if (lower.includes("rate limit") || lower.includes("429") || lower.includes("throttled") || lower.includes("too many requests") || lower.includes("maximum requests")) return "Rate Limit";
    if (lower.includes("quota")) return "Quota Exceeded";
    if (lower.includes("subscription")) return "Subscription Issue";
    if (lower.includes("recorded error")) return "API Rate Limit";
    if (lower.includes("exhausted") || lower.includes("exceeded") || lower.includes("limit")) return "Limit Hit";
    return null;
}

export function formatAlertErrorMessage(message?: string | null): string {
    if (!message) return "";
    const lower = message.toLowerCase();
    if (lower.includes("recorded error")) {
        return `⚠️ API / Rate limit reached: ${message}`;
    }
    if (isLimitError(message)) {
        return message.startsWith("⚠️") ? message : `⚠️ ${message}`;
    }
    return message;
}

// Shared status -> chip color mapping.
// Partial success defaults to warning (amber), but upgrades to error (red)
// if a daily/monthly/rate limit or quota was hit.
export function getPipelineStatusColor(status: string, message?: string | null, platform?: string | null): PipelineStatusColor {
    switch (status.toUpperCase()) {
        case "SUCCESS":
            return "success";

        case "PARTIAL_SUCCESS":
            return isLimitError(message, platform) ? "error" : "warning";

        case "RUNNING":
            return "info";

        default:
            return "error";
    }
}
