
import axios from "axios";

import {
    getToken,
    clearToken,
    UNAUTHORIZED_EVENT,
} from "./tokenStorage";

// ============================================================
// API CONFIGURATION
// ============================================================

// Supports either:
// VITE_API_BASE_URL=http://localhost:8000
// VITE_API_BASE_URL=http://localhost:8000/api
//
// Normalize the base URL to prevent /api/api/... URLs.

const configuredBaseUrl = (
    import.meta.env.VITE_API_BASE_URL as string | undefined
)?.trim().replace(/\/+$/, "");

// An empty value in a production (Docker) build means "same origin": calls
// go to relative /api/... URLs and nginx proxies them to the backend. Only
// local dev falls back to localhost:8000. Without this, a deployed build
// would send every request to the *viewer's* own localhost:8000.
const API_BASE_URL = configuredBaseUrl
    ? configuredBaseUrl.replace(/\/api$/i, "")
    : import.meta.env.PROD
        ? ""
        : "http://localhost:8000";

const api = axios.create({
    baseURL: API_BASE_URL,
    headers: {
        "Content-Type": "application/json",
    },
    timeout: 60000,
});

// ============================================================
// REQUEST INTERCEPTOR
// ============================================================

api.interceptors.request.use(
    (config) => {
        const token = getToken();

        config.headers = config.headers ?? {};

        if (token && token.trim()) {
            config.headers.Authorization = `Bearer ${token.trim()}`;
        }

        return config;
    },
    (error) => Promise.reject(error),
);

// ============================================================
// RESPONSE INTERCEPTOR
// ============================================================

api.interceptors.response.use(
    (response) => response,
    (error) => {
        const status = error?.response?.status;
        const requestUrl = String(error?.config?.url ?? "");

        const isLoginRequest = /\/auth\/login(?:\?|$)/i.test(requestUrl);

        if (status === 401 && !isLoginRequest) {
            clearToken();

            if (typeof window !== "undefined") {
                window.dispatchEvent(
                    new Event(UNAUTHORIZED_EVENT),
                );
            }
        }

        return Promise.reject(error);
    },
);

export default api;

