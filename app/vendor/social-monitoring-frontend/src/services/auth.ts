import api from "./api";

import type { AuthUser, LoginResponse } from "../types/auth";

export async function login(

    email: string,

    password: string,

) {

    const response = await api.post<LoginResponse>("/api/auth/login", {

        email,

        password,

    });

    return response.data;

}

export async function getCurrentUser() {

    const response = await api.get<AuthUser>("/api/auth/me");

    return response.data;

}

export async function changePassword(

    currentPassword: string,

    newPassword: string,

) {

    const response = await api.post<{ message: string }>("/api/auth/change-password", {

        current_password: currentPassword,

        new_password: newPassword,

    });

    return response.data;

}
