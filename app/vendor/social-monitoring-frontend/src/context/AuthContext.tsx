import {
    createContext,
    useContext,
    useCallback,
    useEffect,
    useState,
} from "react";

import type { ReactNode } from "react";

import { useNavigate } from "react-router-dom";

import {
    login as loginRequest,
    getCurrentUser,
    changePassword as changePasswordRequest,
} from "../services/auth";

import {
    getToken,
    setToken,
    clearToken,
    UNAUTHORIZED_EVENT,
} from "../services/tokenStorage";

import type { AuthUser } from "../types/auth";

interface AuthContextType {

    user: AuthUser | null;

    isAuthenticated: boolean;

    isLoading: boolean;

    login: (email: string, password: string) => Promise<void>;

    logout: () => void;

    changePassword: (currentPassword: string, newPassword: string) => Promise<void>;

}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {

    const navigate = useNavigate();

    const [user, setUser] = useState<AuthUser | null>(null);
    const [isLoading, setIsLoading] = useState<boolean>(() => getToken() !== null);

    useEffect(() => {

        const token = getToken();

        if (!token) {

            return;

        }

        getCurrentUser()
            .then((currentUser) => {

                setUser(currentUser);

            })
            .catch(() => {

                clearToken();

            })
            .finally(() => {

                setIsLoading(false);

            });

    }, []);

    const logout = useCallback(() => {

        clearToken();

        setUser(null);

        navigate("/login", { replace: true });

    }, [navigate]);

    useEffect(() => {

        function handleUnauthorized() {

            setUser(null);

            navigate("/login", { replace: true });

        }

        window.addEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);

        return () => {

            window.removeEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);

        };

    }, [navigate]);

    async function login(email: string, password: string) {

        const result = await loginRequest(email, password);

        setToken(result.access_token);

        setUser(result.user);

    }

    async function changePassword(currentPassword: string, newPassword: string) {

        await changePasswordRequest(currentPassword, newPassword);

    }

    return (

        <AuthContext.Provider
            value={{
                user,
                isAuthenticated: user !== null,
                isLoading,
                login,
                logout,
                changePassword,
            }}
        >

            {children}

        </AuthContext.Provider>

    );

}

export function useAuth() {

    const context = useContext(AuthContext);

    if (!context) {

        throw new Error(
            "useAuth must be used inside AuthProvider."
        );

    }

    return context;

}
