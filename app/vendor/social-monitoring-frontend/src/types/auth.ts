import type { UserRole } from "./user";

export interface AuthUser {

    id: number;

    email: string;

    name: string;

    role: UserRole;

}

export interface LoginResponse {

    access_token: string;

    token_type: string;

    user: AuthUser;

}
