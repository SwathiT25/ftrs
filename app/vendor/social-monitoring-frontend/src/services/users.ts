import api from "./api";

import type {
    User,
    CreateUserPayload,
    UpdateUserPayload,
} from "../types/user";

export async function getUsers() {

    const response = await api.get<User[]>("/api/users");

    return response.data;

}

export async function createUser(

    payload: CreateUserPayload,

) {

    const response = await api.post<User>("/api/users", payload);

    return response.data;

}

export async function updateUser(

    id: number,

    payload: UpdateUserPayload,

) {

    const response = await api.patch<User>(`/api/users/${id}`, payload);

    return response.data;

}

export async function resetUserPassword(

    id: number,

    newPassword: string,

) {

    const response = await api.post<{ message: string }>(`/api/users/${id}/reset-password`, {

        new_password: newPassword,

    });

    return response.data;

}
