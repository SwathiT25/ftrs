import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { Channel } from "../types/channel";

export async function getChannels() {

    const response = await api.get<Channel[]>("/api/channels");

    return response.data;

}

export async function addChannel(

    name: string,

    url: string,

    channelId: string,

) {

    const response = await api.post("/api/channels", {

        name,

        url,

        channel_id: channelId,

    });
    if (response.data?.success !== false) {
        await recordTargetAdded("youtube", "channel", name).catch(() => {});
    }
    return response;

}

export async function updateChannel(

    id: number,

    name: string,

    url: string,

    channelId: string,

) {

    return api.put(`/api/channels/${id}`, {

        name,

        url,

        channel_id: channelId,

    });

}

export async function deleteChannel(

    id: number,

) {

    return api.delete(`/api/channels/${id}`);

}

export async function toggleChannel(

    id: number,

) {

    return api.patch(`/api/channels/${id}/toggle`);

}