import api from "./api";

import type {
    AlertEmail,
    CreateAlertEmailPayload,
    UpdateAlertEmailPayload,
} from "../types/alertEmail";

export async function getAlertEmails() {

    const response = await api.get<AlertEmail[]>("/api/alert-emails");

    return response.data;

}

export async function createAlertEmail(

    payload: CreateAlertEmailPayload,

) {

    const response = await api.post<AlertEmail>("/api/alert-emails", payload);

    return response.data;

}

export async function updateAlertEmail(

    id: number,

    payload: UpdateAlertEmailPayload,

) {

    const response = await api.patch<AlertEmail>(`/api/alert-emails/${id}`, payload);

    return response.data;

}

export async function deleteAlertEmail(

    id: number,

) {

    const response = await api.delete<{ message: string }>(`/api/alert-emails/${id}`);

    return response.data;

}
