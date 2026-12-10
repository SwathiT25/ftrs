export interface AlertEmail {

    id: number;

    email: string;

    label: string | null;

    is_active: boolean;

    created_at: string;

}

export interface CreateAlertEmailPayload {

    email: string;

    label?: string | null;

}

export interface UpdateAlertEmailPayload {

    label?: string | null;

    is_active?: boolean;

}
