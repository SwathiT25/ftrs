import { Navigate, Outlet } from "react-router-dom";

import { useAuth } from "../context/AuthContext";

export default function RequireAdmin() {

    const { user } = useAuth();

    if (user?.role !== "admin") {

        return (
            <Navigate
                to="/settings"
                replace
            />
        );

    }

    return <Outlet />;

}
