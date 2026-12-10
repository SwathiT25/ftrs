import { Box } from "@mui/material";
import { Outlet } from "react-router-dom";

import Sidebar from "../../components/layout/Sidebar";
import TopBar from "../../components/layout/TopBar";
import { FORTRESS } from "../../theme/fortress";

export default function AppLayout() {
    return (
        <Box
            sx={{
                display: "flex",
                height: "100%",
                minHeight: "100vh",
                width: "100%",
                overflow: "hidden",
                bgcolor: "background.default",
            }}
        >
            <Sidebar />

            <Box
                sx={{
                    flexGrow: 1,
                    minWidth: 0,
                    height: "100%",
                    display: "flex",
                    flexDirection: "column",
                    overflow: "hidden",
                }}
            >
                {/* Embedded in Fortress: the platform's own header (outside this
                    iframe) already carries notifications/theme toggle/branding
                    for the whole page, so this app renders no header of its own. */}
                {!FORTRESS && <TopBar />}

                <Box
                    component="main"
                    sx={{
                        flexGrow: 1,
                        overflowY: "auto",
                        overflowX: "hidden",
                        p: { xs: 1.5, sm: 2, lg: 2.5 },
                        width: "100%",
                        height: "100%",
                        minWidth: 0,
                    }}
                >
                    <Box sx={{ width: "100%", height: "100%" }}>
                        <Outlet />
                    </Box>
                </Box>
            </Box>
        </Box>
    );
}
