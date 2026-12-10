import { recordTargetAdded } from "./targetMetadata";
import api from "./api";
import type { TelegramChannel } from "../types/telegramPipeline";


export async function getTelegramChannels(): Promise<TelegramChannel[]> {
    const response = await api.get<TelegramChannel[]>("/api/platforms/telegram/channels");
    return response.data;
}

export async function createTelegramChannel(name: string, url: string, channelId: string) {
    const response = await api.post("/api/platforms/telegram/channels", {
        name,
        url,
        channel_id: channelId,
    });
    if (response.data?.success !== false) {
        await recordTargetAdded("telegram", "channel", name).catch(() => {});
    }
    return response;
}

export async function updateTelegramChannel(id: number, name: string, url: string, channelId: string) {
    return api.put(`/api/platforms/telegram/channels/${id}`, {
        name,
        url,
        channel_id: channelId,
    });
}

export async function deleteTelegramChannel(id: number) {
    return api.delete(`/api/platforms/telegram/channels/${id}`);
}

export async function toggleTelegramChannel(id: number) {
    return api.patch(`/api/platforms/telegram/channels/${id}/toggle`);
}
