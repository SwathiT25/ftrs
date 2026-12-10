import { useState } from "react";
import { Box, Typography, IconButton, Tooltip } from "@mui/material";
import ChevronRightRoundedIcon from "@mui/icons-material/ChevronRightRounded";
import ChevronLeftRoundedIcon from "@mui/icons-material/ChevronLeftRounded";

import SidebarSection from "./SidebarSection";
import { mainNavigation, bottomNavigation } from "../../config/navigation";

export default function Sidebar() {
    // Closed / collapsed by default as requested
    const [isCollapsed, setIsCollapsed] = useState(true);

    return (
        <Box
            component="aside"
            sx={{
                width: isCollapsed ? { xs: 52, md: 58 } : { xs: 230, md: 265 },
                height: "100%",
                bgcolor: (theme) => (theme.palette.mode === "dark" ? "#050814" : "background.paper"),
                borderRight: 1,
                borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                display: "flex",
                flexDirection: "column",
                flexShrink: 0,
                transition: "width 0.25s cubic-bezier(0.4, 0, 0.2, 1)",
                overflow: "hidden",
                userSelect: "none",
                zIndex: 10,
            }}
        >
            {/* Header / Collapse Toggle (Images 3 & 4) */}
            <Box
                sx={{
                    height: 52,
                    p: 1.25,
                    borderBottom: 1,
                    borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                    display: "flex",
                    alignItems: "center",
                    justifyContent: isCollapsed ? "center" : "space-between",
                    flexShrink: 0,
                }}
            >
                {!isCollapsed && (
                    <Typography
                        variant="caption"
                        sx={{
                            fontFamily: "monospace",
                            fontWeight: 700,
                            letterSpacing: "0.15em",
                            color: "primary.main",
                            fontSize: "0.75rem",
                            px: 1,
                            textTransform: "uppercase",
                        }}
                    >
                        NAVIGATION
                    </Typography>
                )}

                <Tooltip title={isCollapsed ? "Expand Navigation Sidebar" : "Collapse Navigation Sidebar"} placement="right">
                    <IconButton
                        onClick={() => setIsCollapsed((prev) => !prev)}
                        size="small"
                        sx={{
                            width: 34,
                            height: 34,
                            borderRadius: "8px",
                            border: 1,
                            borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                            bgcolor: (theme) => (theme.palette.mode === "dark" ? "#0A1328" : "action.hover"),
                            color: "text.primary",
                            fontSize: "1.1rem",
                            fontWeight: 700,
                            "&:hover": {
                                borderColor: "primary.main",
                                bgcolor: (theme) => (theme.palette.mode === "dark" ? "#122042" : "action.selected"),
                            },
                        }}
                    >
                        {isCollapsed ? <ChevronRightRoundedIcon fontSize="small" /> : <ChevronLeftRoundedIcon fontSize="small" />}
                    </IconButton>
                </Tooltip>
            </Box>

            {/* Scrollable Navigation Items */}
            <Box
                sx={{
                    flexGrow: 1,
                    overflowY: "auto",
                    overflowX: "hidden",
                    py: 1,
                    scrollbarWidth: "none",
                    "&::-webkit-scrollbar": { display: "none" },
                }}
            >
                {/* No "General" tag: title="" */}
                <SidebarSection
                    items={mainNavigation}
                    isCollapsed={isCollapsed}
                    onExpandSidebar={() => setIsCollapsed(false)}
                />
            </Box>

            {/* Bottom Navigation (Settings) */}
            <Box
                sx={{
                    borderTop: 1,
                    borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                    py: 1,
                    flexShrink: 0,
                }}
            >
                <SidebarSection
                    items={bottomNavigation}
                    isCollapsed={isCollapsed}
                    onExpandSidebar={() => setIsCollapsed(false)}
                />
            </Box>
        </Box>
    );
}
