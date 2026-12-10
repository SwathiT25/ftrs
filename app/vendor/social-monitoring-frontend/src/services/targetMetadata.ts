import api from "./api";

export type PostViewerFilterField = "keywords" | "channels" | "handles" | "numbers" | "search";

export interface TargetMetadataResponse {
    platform: string;
    target_type: string;
    favorites: string[];
    creators: Record<string, string>;
}

export function normalizeTargetKey(value: unknown): string {
    return String(value ?? "").trim().toLowerCase();
}

export async function getTargetMetadata(
    platform: string,
    targetType: string,
): Promise<TargetMetadataResponse> {
    const res = await api.get<TargetMetadataResponse>("/api/target-meta", {
        params: { platform, target_type: targetType },
    });
    return res.data;
}

export async function toggleTargetFavorite(
    platform: string,
    targetType: string,
    targetKey: string,
): Promise<{ success: boolean; favorited: boolean }> {
    const res = await api.post<{ success: boolean; favorited: boolean }>(
        "/api/target-meta/favorite/toggle",
        { platform, target_type: targetType, target_key: targetKey },
    );
    return res.data;
}

export async function recordTargetAdded(
    platform: string,
    targetType: string,
    targetKey: string,
): Promise<{ success: boolean; recorded: boolean; added_by: string; favorited: boolean }> {
    const res = await api.post("/api/target-meta/record-added", {
        platform,
        target_type: targetType,
        target_key: targetKey,
    });
    return res.data;
}

export async function renameTargetMetadata(
    platform: string,
    targetType: string,
    oldKey: string,
    newKey: string,
): Promise<void> {
    await api.post("/api/target-meta/rename", {
        platform,
        target_type: targetType,
        old_key: oldKey,
        new_key: newKey,
    });
}

export async function deleteTargetMetadata(
    platform: string,
    targetType: string,
    targetKey: string,
): Promise<void> {
    await api.post("/api/target-meta/delete", {
        platform,
        target_type: targetType,
        target_key: targetKey,
    });
}

export function buildPostViewerUrl(params: {
    platform: string;
    filterField: PostViewerFilterField;
    values: string[];
}): string {
    const searchParams = new URLSearchParams();
    if (params.platform) {
        searchParams.append("platform", params.platform);
    }
    const cleanValues = Array.from(
        new Set(
            params.values
                .map((v) => String(v ?? "").trim())
                .filter(Boolean),
        ),
    );
    if (params.filterField === "search") {
        if (cleanValues.length > 0) {
            searchParams.set("search", cleanValues[0]);
        }
    } else {
        for (const val of cleanValues) {
            searchParams.append(params.filterField, val);
        }
    }
    return `/post-viewer?${searchParams.toString()}`;
}
