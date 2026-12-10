import {
    AppBar,
    Avatar,
    Box,
    Divider,
    IconButton,
    ListItemIcon,
    Menu,
    MenuItem,
    Toolbar,
    Typography,
} from "@mui/material";

import DarkModeRoundedIcon from "@mui/icons-material/DarkModeRounded";
import LightModeRoundedIcon from "@mui/icons-material/LightModeRounded";
import SettingsRoundedIcon from "@mui/icons-material/SettingsRounded";
import LogoutRoundedIcon from "@mui/icons-material/LogoutRounded";

import { useState } from "react";
import type { MouseEvent } from "react";

import { useThemeMode } from "../../theme/themeContext";
import { useAuth } from "../../context/AuthContext";

import NotificationBell from "./NotificationBell";

// The app-wide top bar carries only global actions (notifications, theme, account);
// every page renders its own title in the content area.

export default function TopBar() {

    const {

        mode,

        toggleTheme,

    } = useThemeMode();

    const { user, logout } = useAuth();

    const [anchorEl, setAnchorEl] = useState<null | HTMLElement>(null);

    function handleMenuOpen(event: MouseEvent<HTMLElement>) {

        setAnchorEl(event.currentTarget);

    }

    function handleMenuClose() {

        setAnchorEl(null);

    }

    return (

        <AppBar
            position="sticky"
            color="inherit"
            elevation={0}
            sx={{
                borderBottom: 1,
                borderColor: "divider",
            }}
        >

            <Toolbar>

                <Box sx={{ flexGrow: 1 }} />

                <NotificationBell />

                <IconButton
                    onClick={toggleTheme}
                >
                    {

                        mode === "dark"

                            ? <LightModeRoundedIcon />

                            : <DarkModeRoundedIcon />

                    }

                </IconButton>

                <IconButton
                    onClick={handleMenuOpen}
                    sx={{ ml: 1 }}
                >

                    <Avatar sx={{ width: 28, height: 28, fontSize: "0.8125rem", bgcolor: "primary.main" }}>

                        {(user?.name ?? "?").charAt(0).toUpperCase()}

                    </Avatar>

                </IconButton>

                <Menu
                    anchorEl={anchorEl}
                    open={Boolean(anchorEl)}
                    onClose={handleMenuClose}
                    anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
                    transformOrigin={{ vertical: "top", horizontal: "right" }}
                >

                    <Box sx={{ px: 2, py: 1 }}>

                        <Typography
                            variant="subtitle2"
                            sx={{ fontWeight: 700 }}
                        >

                            {user?.name}

                        </Typography>

                        <Typography
                            variant="caption"
                            color="text.secondary"
                        >

                            {user?.email}

                        </Typography>

                    </Box>

                    <Divider />

                    <MenuItem
                        onClick={() => {

                            handleMenuClose();

                            if (window.parent && window.parent !== window) {
                                window.parent.location.href = "/profile";
                            } else {
                                window.location.href = "/profile";
                            }

                        }}
                    >

                        <ListItemIcon>

                            <SettingsRoundedIcon fontSize="small" />

                        </ListItemIcon>

                        Profile & Settings

                    </MenuItem>

                    <MenuItem
                        onClick={() => {

                            handleMenuClose();

                            logout();

                        }}
                    >

                        <ListItemIcon>

                            <LogoutRoundedIcon fontSize="small" />

                        </ListItemIcon>

                        Log out

                    </MenuItem>

                </Menu>

            </Toolbar>

        </AppBar>

    );

}