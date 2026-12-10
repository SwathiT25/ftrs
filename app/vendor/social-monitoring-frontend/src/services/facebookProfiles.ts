import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { FacebookProfile } from "../types/facebookProfile";

export async function getProfiles() {

    const response = await api.get<FacebookProfile[]>(
        "/api/platforms/facebook/profiles"
    );

    return response.data;

}

export async function addProfile(

    name: string,

    url: string,

) {

    const response = await api.post(
        "/api/platforms/facebook/profiles",
        {
            name,
            url,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("facebook", "profile", name).catch(() => {});
    }
    return response.data;

}

export async function updateProfile(

    id: number,

    name: string,

    url: string,

) {

    const response = await api.put(

        `/api/platforms/facebook/profiles/${id}`,

        {

            name,

            url,

        }

    );

    return response.data;

}

export async function deleteProfile(

    id: number,

) {

    const response = await api.delete(

        `/api/platforms/facebook/profiles/${id}`

    );

    return response.data;

}

export async function toggleProfile(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/facebook/profiles/${id}/toggle`

    );

    return response.data;

}
