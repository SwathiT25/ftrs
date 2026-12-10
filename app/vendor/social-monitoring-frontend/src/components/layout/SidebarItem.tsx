import {
    Box,
    Typography,
    Chip,
    Tooltip,
} from "@mui/material";
import { alpha } from "@mui/material/styles";
import { radius, spacing, transitions } from "../../theme/tokens";
import type { SvgIconComponent } from "@mui/icons-material";
import { Link as RouterLink, useLocation } from "react-router-dom";
import KeyboardArrowDownRoundedIcon from "@mui/icons-material/KeyboardArrowDownRounded";
import KeyboardArrowRightRoundedIcon from "@mui/icons-material/KeyboardArrowRightRounded";

interface SidebarItemProps {
    icon: SvgIconComponent;
    label: string;
    active?: boolean;
    indent?: number | boolean;
    path?: string;
    expanded?: boolean;
    hasChildren?: boolean;
    badge?: string;
    isCollapsed?: boolean;
    onClick?: () => void;
}

export default function SidebarItem({
    icon: IconComponent,
    label,
    active = false,
    indent = 0,
    expanded = false,
    hasChildren = false,
    badge,
    isCollapsed = false,
    path,
    onClick,
}: SidebarItemProps) {
    const location = useLocation();

    const isSelected = path !== undefined ? location.pathname === path : active;
    const indentLevel = typeof indent === "number" ? indent : indent ? 1 : 0;

    // Collapsed icon-only item (Image 3)
    if (isCollapsed) {
        return (
            <Tooltip title={label + (badge ? ` (${badge})` : "")} placement="right" arrow>
                <Box
                    component={path ? RouterLink : "div"}
                    to={path}
                    onClick={onClick}
                    sx={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        width: 40,
                        height: 40,
                        mx: "auto",
                        my: 0.5,
                        borderRadius: "10px",
                        cursor: "pointer",
                        position: "relative",
                        transition: transitions.normal,
                        bgcolor: (theme) =>
                            isSelected
                                ? alpha(theme.palette.primary.main, 0.16)
                                : "transparent",
                        color: isSelected ? "primary.main" : "text.secondary",
                        textDecoration: "none",
                        "&:hover": {
                            bgcolor: (theme) =>
                                isSelected
                                    ? alpha(theme.palette.primary.main, 0.22)
                                    : alpha(theme.palette.action.hover, 0.8),
                            color: isSelected ? "primary.main" : "text.primary",
                        },
                    }}
                >
                    {isSelected && (
                        <Box
                            sx={{
                                position: "absolute",
                                left: -8,
                                top: 8,
                                bottom: 8,
                                width: 3.5,
                                bgcolor: "primary.main",
                                borderRadius: "0 4px 4px 0",
                                boxShadow: (theme) => `0 0 8px ${theme.palette.primary.main}`,
                            }}
                        />
                    )}
                    <IconComponent sx={{ fontSize: 20 }} />
                </Box>
            </Tooltip>
        );
    }

    // Expanded full item (Image 4)
    return (
        <Box
            component={path ? RouterLink : "div"}
            to={path}
            onClick={onClick}
            sx={{
                display: "flex",
                alignItems: "center",
                gap: spacing.md / 8,
                px: 1.5,
                py: 0.8,
                mx: 1,
                mt: 0.3,
                borderRadius: radius.medium / 8,
                cursor: "pointer",
                transition: transitions.normal,
                position: "relative",
                pl: indentLevel > 0 ? 1.5 + indentLevel * 2 : 1.5,
                bgcolor: (theme) =>
                    isSelected ? alpha(theme.palette.primary.main, 0.12) : "transparent",
                color: isSelected ? "primary.main" : "text.primary",
                textDecoration: "none",
                "&:hover": {
                    bgcolor: (theme) =>
                        isSelected
                            ? alpha(theme.palette.primary.main, 0.18)
                            : theme.palette.action.hover,
                },
            }}
        >
            {isSelected && (
                <Box
                    sx={{
                        position: "absolute",
                        left: -4,
                        top: 6,
                        bottom: 6,
                        width: 3.5,
                        bgcolor: "primary.main",
                        borderRadius: "0 4px 4px 0",
                        boxShadow: (theme) => `0 0 8px ${theme.palette.primary.main}`,
                    }}
                />
            )}

            <Box
                sx={{
                    display: "flex",
                    alignItems: "center",
                    width: 20,
                    color: isSelected ? "primary.main" : "text.secondary",
                }}
            >
                <IconComponent sx={{ fontSize: 18 }} />
            </Box>

            <Typography
                variant={indentLevel > 0 ? "body2" : "subtitle2"}
                sx={{
                    fontWeight: isSelected ? 600 : 500,
                    fontSize: indentLevel > 0 ? "0.8125rem" : "0.875rem",
                    flexGrow: 1,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                }}
            >
                {label}
            </Typography>

            {badge && (
                <Chip
                    label={badge}
                    size="small"
                    color="primary"
                    variant="outlined"
                    sx={{
                        height: 18,
                        fontSize: "0.65rem",
                        fontWeight: 700,
                        px: 0.5,
                        borderColor: "primary.main",
                    }}
                />
            )}

            {hasChildren &&
                (expanded ? (
                    <KeyboardArrowDownRoundedIcon fontSize="small" sx={{ color: "text.secondary" }} />
                ) : (
                    <KeyboardArrowRightRoundedIcon fontSize="small" sx={{ color: "text.secondary" }} />
                ))}
        </Box>
    );
}
