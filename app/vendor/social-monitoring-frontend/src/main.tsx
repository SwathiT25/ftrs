import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/inter/700.css";

import {
    QueryClient,
    QueryClientProvider,
} from "@tanstack/react-query";

import React from "react";
import ReactDOM from "react-dom/client";

import { BrowserRouter } from "react-router-dom";

import App from "./App";

import "./index.css";

import { AppThemeProvider } from "./theme/themeContext";
import { AuthProvider } from "./context/AuthContext";

const queryClient = new QueryClient();

ReactDOM.createRoot(
    document.getElementById("root")!
).render(

    <React.StrictMode>

        <QueryClientProvider client={queryClient}>

            <BrowserRouter basename="/social-app">

                <AppThemeProvider>

                    <AuthProvider>

                        <App />

                    </AuthProvider>

                </AppThemeProvider>

            </BrowserRouter>

        </QueryClientProvider>

    </React.StrictMode>

);