export type UserRole = "admin" | "user";

export interface User {

    id: number;

    email: string;

    name: string;

    role: UserRole;

    is_active: boolean;

    created_at: string;

}

export interface CreateUserPayload {

    email: string;

    name: string;

    password: string;

    role: UserRole;

}

export interface UpdateUserPayload {

    name?: string;

    role?: UserRole;

    is_active?: boolean;

}
