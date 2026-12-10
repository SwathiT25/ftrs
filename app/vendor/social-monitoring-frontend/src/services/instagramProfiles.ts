import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { InstagramProfile } from "../types/instagramProfile";

export async function getProfiles() {

    const response = await api.get<InstagramProfile[]>(
        "/api/platforms/instagram/profiles"
    );

    return response.data;

}

export async function addProfile(
    profile: string
) {

    const response = await api.post(
        "/api/platforms/instagram/profiles",
        {
            profile,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("instagram", "profile", profile).catch(() => {});
    }
    return response.data;

}

export async function updateProfile(

    id: number,

    profile: string,

) {

    const response = await api.put(

        `/api/platforms/instagram/profiles/${id}`,

        {

            profile,

        }

    );

    return response.data;

}

export async function deleteProfile(

    id: number,

) {

    const response = await api.delete(

        `/api/platforms/instagram/profiles/${id}`

    );

    return response.data;

}

export async function toggleProfile(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/instagram/profiles/${id}/toggle`

    );

    return response.data;

}
