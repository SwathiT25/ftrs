import {
    Stack,
    Tab,
    Tabs,
} from "@mui/material";

import { Outlet, useLocation, useNavigate } from "react-router-dom";

import PageHeader from "../../components/common/PageHeader/PageHeader";

import { useAuth } from "../../context/AuthContext";

export default function SettingsPage() {

    const { user } = useAuth();

    const location = useLocation();
    const navigate = useNavigate();

    const currentTab = location.pathname.endsWith("/users")
        ? "users"
        : location.pathname.endsWith("/alerts")
            ? "alerts"
            : "account";

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Settings"

                subtitle="Manage your account and platform access"

            />

            <Tabs
                value={currentTab}
                onChange={(_, value) => {

                    navigate(value === "account" ? "/settings" : `/settings/${value}`);

                }}
            >

                <Tab
                    label="Account"
                    value="account"
                />

                {user?.role === "admin" && (

                    <Tab
                        label="Users"
                        value="users"
                    />

                )}

                {user?.role === "admin" && (

                    <Tab
                        label="Alerts"
                        value="alerts"
                    />

                )}

            </Tabs>

            <Outlet />

        </Stack>

    );

}
