import {
    createContext,
    useContext,
    useEffect,
    useMemo,
    useState,
} from "react";

import type { ReactNode } from "react";

import { ThemeProvider } from "@mui/material/styles";
import CssBaseline from "@mui/material/CssBaseline";

import lightTheme from "./lightTheme";
import darkTheme from "./darkTheme";
import { FORTRESS, hostThemeMode, onHostThemeChange } from "./fortress";

type ThemeMode = "light" | "dark";

interface ThemeContextType {
    mode: ThemeMode;
    toggleTheme: () => void;
}

const ThemeContext = createContext<ThemeContextType | undefined>(undefined);

export function AppThemeProvider({ children }: { children: ReactNode }) {

    // In Fortress the platform TopBar owns the theme toggle; follow it.
    const [mode, setMode] = useState<ThemeMode>(() => FORTRESS ? hostThemeMode() : "dark");

    useEffect(() => FORTRESS ? onHostThemeChange(setMode) : undefined, []);

    const toggleTheme = () => {

        setMode((prev) => (prev === "light" ? "dark" : "light"));

    };

    const theme = useMemo(() => {

        return mode === "light"
            ? lightTheme
            : darkTheme;

    }, [mode]);

    return (

        <ThemeContext.Provider
            value={{
                mode,
                toggleTheme
            }}
        >

            <ThemeProvider theme={theme}>

                <CssBaseline />

                {children}

            </ThemeProvider>

        </ThemeContext.Provider>

    );

}

export function useThemeMode() {

    const context = useContext(ThemeContext);

    if (!context) {

        throw new Error(
            "useThemeMode must be used inside AppThemeProvider."
        );

    }

    return context;

}