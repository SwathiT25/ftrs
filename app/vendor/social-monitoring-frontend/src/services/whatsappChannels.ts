import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { WhatsappChannel } from "../types/whatsapp";

export async function getChannels() {

    const response = await api.get<WhatsappChannel[]>(
        "/api/platforms/whatsapp/channels"
    );

    return response.data;

}

export async function createChannel(
    name: string,
) {

    const response = await api.post(
        "/api/platforms/whatsapp/channels",
        {
            name,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("whatsapp", "channel", name).catch(() => {});
    }
    return response.data;

}

export async function updateChannel(

    id: number,

    name: string,

) {

    const response = await api.put(

        `/api/platforms/whatsapp/channels/${id}`,

        {

            name,

        }

    );

    return response.data;

}

export async function deleteChannel(

    id: number,

) {

    const response = await api.delete(

        `/api/platforms/whatsapp/channels/${id}`

    );

    return response.data;

}

export async function toggleChannel(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/whatsapp/channels/${id}/toggle`

    );

    return response.data;

}
