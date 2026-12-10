import { createTheme } from "@mui/material/styles";
import type { PaletteMode } from "@mui/material";
import type {} from "@mui/x-data-grid/themeAugmentation";

import {
    FORTRESS,
    FORTRESS_FONT_UI,
    fortressTokens,
} from "./fortress";

/**
 * One theme factory for light + dark so both stay visually identical apart
 * from colour tokens. Design goals: compact (13-14px base), flat bordered
 * surfaces instead of shadows, quiet colour, small controls.
 */

const FONT =
    '"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';

const tokens = {
    light: {
        primary: "#2F5BEA",
        secondary: "#6366F1",
        success: "#16A34A",
        warning: "#D97706",
        error: "#DC2626",
        info: "#0891B2",
        bg: "#F6F7F9",
        paper: "#FFFFFF",
        divider: "#E5E7EB",
        text: "#111827",
        textSecondary: "#6B7280",
        subtle: "#F9FAFB",
        hover: "rgba(17,24,39,0.04)",
    },
    dark: {
        primary: "#6C8DF5",
        secondary: "#818CF8",
        success: "#34D399",
        warning: "#FBBF24",
        error: "#F87171",
        info: "#22D3EE",
        bg: "#0B1018",
        paper: "#121926",
        divider: "rgba(255,255,255,0.08)",
        text: "#E6EAF2",
        textSecondary: "#8B96A8",
        subtle: "rgba(255,255,255,0.025)",
        hover: "rgba(255,255,255,0.05)",
    },
} as const;

// Fortress mode: S2 Grid's text styling (Fotress_SNSF/src/pages/S2Grid/
// S2Grid.module.css) -- page titles like .panelTitle (uppercase, tracked),
// card titles like .panelSectionTitle, section labels like .labelRow, and
// its dense body scale (.leftPanel/.rightPanel set font-size: 12px as the
// ambient size, with most labels running 9.5-11px and emphasis numbers
// 13-15px -- tallied directly from S2Grid.module.css).
const pageTitle = { fontWeight: 700, letterSpacing: "0.06em", textTransform: "uppercase" } as const;

const fortressType = FORTRESS
    ? {
        fontFamily: FORTRESS_FONT_UI,
        fontSize: 12,
        h1: { fontSize: "1.5rem", ...pageTitle },
        h2: { fontSize: "1.375rem", ...pageTitle },
        h3: { fontSize: "1.25rem", ...pageTitle },
        h4: { fontSize: "1.125rem", ...pageTitle },
        h5: { fontSize: "0.9375rem", fontWeight: 700 },
        h6: { fontSize: "0.8125rem", fontWeight: 700 },
        subtitle1: { fontSize: "0.8125rem", fontWeight: 700 },
        subtitle2: { fontSize: "0.75rem", fontWeight: 600 },
        body1: { fontSize: "0.75rem", lineHeight: 1.5 },
        body2: { fontSize: "0.6875rem", lineHeight: 1.5 },
        caption: { fontSize: "0.625rem" },
        button: { fontSize: "0.75rem", fontWeight: 600, textTransform: "none" },
        overline: { fontSize: "0.625rem", fontWeight: 700, letterSpacing: "0.04em" },
    }
    : {};

export function createAppTheme(mode: PaletteMode) {
    const t = FORTRESS ? fortressTokens[mode] : tokens[mode];
    // S2 Grid's .tile / .chartCard radius.
    const cardRadius = FORTRESS ? 5 : 10;

    return createTheme({
        palette: {
            mode,
            primary: { main: t.primary },
            secondary: { main: t.secondary },
            success: { main: t.success },
            warning: { main: t.warning },
            error: { main: t.error },
            info: { main: t.info },
            background: { default: t.bg, paper: t.paper },
            text: { primary: t.text, secondary: t.textSecondary },
            divider: t.divider,
            action: { hover: t.hover },
        },

        shape: { borderRadius: FORTRESS ? 5 : 8 },

        typography: {
            fontFamily: FONT,
            fontSize: 13,
            h1: { fontSize: "1.75rem", fontWeight: 600, letterSpacing: "-0.02em" },
            h2: { fontSize: "1.5rem", fontWeight: 600, letterSpacing: "-0.02em" },
            h3: { fontSize: "1.25rem", fontWeight: 600, letterSpacing: "-0.015em" },
            h4: { fontSize: "1.125rem", fontWeight: 600, letterSpacing: "-0.01em" },
            h5: { fontSize: "1rem", fontWeight: 600, letterSpacing: "-0.01em" },
            h6: { fontSize: "0.875rem", fontWeight: 600 },
            subtitle1: { fontSize: "0.875rem", fontWeight: 600 },
            subtitle2: { fontSize: "0.8125rem", fontWeight: 500 },
            body1: { fontSize: "0.8125rem", lineHeight: 1.5 },
            body2: { fontSize: "0.75rem", lineHeight: 1.5 },
            caption: { fontSize: "0.6875rem" },
            overline: { fontSize: "0.6875rem", fontWeight: 600, letterSpacing: "0.06em" },
            button: { fontSize: "0.8125rem", fontWeight: 500, textTransform: "none" },
            ...fortressType,
        },

        components: {
            MuiCssBaseline: {
                styleOverrides: {
                    body: {
                        WebkitFontSmoothing: "antialiased",
                        MozOsxFontSmoothing: "grayscale",
                        fontFeatureSettings: '"cv11", "ss01"',
                    },
                    "*::-webkit-scrollbar": { width: 8, height: 8 },
                    "*::-webkit-scrollbar-thumb": {
                        background: t.divider,
                        borderRadius: 8,
                    },
                    "*::-webkit-scrollbar-thumb:hover": {
                        background: t.textSecondary,
                    },
                },
            },

            MuiPaper: {
                styleOverrides: { root: { backgroundImage: "none" } },
            },

            MuiCard: {
                defaultProps: { elevation: 0 },
                styleOverrides: {
                    root: {
                        border: `1px solid ${t.divider}`,
                        borderRadius: cardRadius,
                        boxShadow: "none",
                    },
                },
            },
            MuiCardContent: {
                styleOverrides: {
                    // S2 Grid's .chartCard/.panelSection padding (10-12px) vs the
                    // standalone app's roomier 16px.
                    root: FORTRESS
                        ? { padding: 12, "&:last-child": { paddingBottom: 12 } }
                        : { padding: 16, "&:last-child": { paddingBottom: 16 } },
                },
            },

            MuiAppBar: {
                defaultProps: { elevation: 0, color: "inherit" },
                styleOverrides: {
                    root: {
                        backgroundColor: t.paper,
                        backgroundImage: "none",
                        boxShadow: "none",
                    },
                },
            },
            MuiToolbar: {
                styleOverrides: {
                    root: { minHeight: "56px !important" },
                },
            },

            MuiButton: {
                defaultProps: { disableElevation: true, size: "small" },
                styleOverrides: {
                    root: { borderRadius: 8, padding: "5px 12px" },
                    sizeSmall: { fontSize: "0.8125rem" },
                },
            },
            MuiIconButton: {
                styleOverrides: { root: { borderRadius: 8 } },
            },

            MuiTextField: { defaultProps: { size: "small" } },
            MuiFormControl: { defaultProps: { size: "small" } },
            MuiSelect: { defaultProps: { size: "small" } },
            MuiOutlinedInput: {
                styleOverrides: {
                    root: { fontSize: "0.8125rem", borderRadius: 8 },
                    notchedOutline: { borderColor: t.divider },
                },
            },
            MuiInputLabel: { styleOverrides: { root: { fontSize: "0.8125rem" } } },
            MuiMenuItem: {
                styleOverrides: { root: { fontSize: "0.8125rem", minHeight: 34 } },
            },

            MuiTableContainer: {
                styleOverrides: { root: { borderRadius: cardRadius } },
            },
            MuiTableCell: {
                styleOverrides: {
                    root: {
                        fontSize: FORTRESS ? "0.6875rem" : "0.8125rem",
                        padding: FORTRESS ? "7px 12px" : "9px 14px",
                        borderBottom: `1px solid ${t.divider}`,
                    },
                    head: {
                        fontSize: FORTRESS ? "0.625rem" : "0.6875rem",
                        fontWeight: 600,
                        textTransform: "uppercase",
                        letterSpacing: "0.05em",
                        color: t.textSecondary,
                        backgroundColor: t.subtle,
                        whiteSpace: "nowrap",
                    },
                },
            },
            MuiTableRow: {
                styleOverrides: {
                    root: {
                        "&:last-child td": { borderBottom: 0 },
                    },
                },
            },
            MuiTablePagination: {
                styleOverrides: {
                    root: { fontSize: "0.75rem" },
                    selectLabel: { fontSize: "0.75rem" },
                    displayedRows: { fontSize: "0.75rem" },
                },
            },

            MuiDataGrid: {
                defaultProps: { density: "compact" },
                styleOverrides: {
                    root: {
                        fontSize: "0.8125rem",
                        border: `1px solid ${t.divider}`,
                        borderRadius: cardRadius,
                        "--DataGrid-t-color-border-base": t.divider,
                        "& .MuiDataGrid-columnHeaders": {
                            backgroundColor: t.subtle,
                        },
                        "& .MuiDataGrid-columnHeaderTitle": {
                            fontSize: "0.75rem",
                            fontWeight: 600,
                            color: t.textSecondary,
                        },
                        // Keep the separator: it is the drag handle for resizing columns.
                        "& .MuiDataGrid-columnSeparator": {
                            color: t.divider,
                            opacity: 1,
                            zIndex: 2,
                        },
                        "& .MuiDataGrid-columnSeparator--resizable": {
                            cursor: "col-resize",
                            "&:hover, &.MuiDataGrid-columnSeparator--resizing": {
                                color: t.primary,
                            },
                        },
                        "& .MuiDataGrid-columnHeader .MuiDataGrid-menuIcon": {
                            display: "none",
                        },
                        "& .MuiDataGrid-columnHeader:hover .MuiDataGrid-menuIcon": {
                            display: "flex",
                        },
                        "& .MuiDataGrid-cell:focus, & .MuiDataGrid-columnHeader:focus": {
                            outline: "none",
                        },
                        "& .MuiDataGrid-cell:focus-within, & .MuiDataGrid-columnHeader:focus-within": {
                            outline: "none",
                        },
                        "& .MuiDataGrid-row:hover": { backgroundColor: t.hover },
                        "& .MuiDataGrid-footerContainer": { minHeight: 44 },
                    },
                },
            },

            MuiChip: {
                styleOverrides: {
                    root: {
                        height: FORTRESS ? 20 : 22,
                        fontSize: FORTRESS ? "0.625rem" : "0.6875rem",
                        fontWeight: FORTRESS ? 700 : 500,
                        borderRadius: FORTRESS ? 4 : 6,
                    },
                    label: { paddingLeft: 8, paddingRight: 8 },
                    sizeSmall: { height: 20 },
                },
            },

            MuiTabs: {
                styleOverrides: { root: { minHeight: 38 } },
            },
            MuiTab: {
                styleOverrides: {
                    root: {
                        minHeight: 38,
                        fontSize: "0.8125rem",
                        fontWeight: 500,
                        textTransform: "none",
                        padding: "6px 14px",
                    },
                },
            },

            MuiDialog: {
                styleOverrides: { paper: { borderRadius: 12 } },
            },
            MuiDialogTitle: {
                styleOverrides: {
                    root: { fontSize: "1rem", fontWeight: 600, padding: "16px 20px" },
                },
            },
            MuiDialogContent: {
                styleOverrides: { root: { padding: "8px 20px" } },
            },
            MuiDialogActions: {
                styleOverrides: { root: { padding: "12px 20px" } },
            },

            MuiTooltip: {
                styleOverrides: {
                    tooltip: { fontSize: "0.6875rem", borderRadius: 6 },
                },
            },
            MuiAlert: {
                styleOverrides: {
                    root: { fontSize: "0.8125rem", borderRadius: 8, padding: "2px 12px" },
                },
            },
            MuiLinearProgress: {
                styleOverrides: { root: { borderRadius: 4, height: 6 } },
            },
            MuiDivider: {
                styleOverrides: { root: { borderColor: t.divider } },
            },
        },
    });
}
