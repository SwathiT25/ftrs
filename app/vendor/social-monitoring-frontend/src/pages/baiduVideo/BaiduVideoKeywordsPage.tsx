
import { useRef, useState } from "react";
import {
    Alert,
    Box,
    Button,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    Stack,
    Typography,
} from "@mui/material";

import BaiduVideoKeywordForm, {
    type BaiduVideoKeywordFormHandle,
    type BaiduVideoKeywordFormValues,
} from "../../components/baiduVideo/BaiduVideoKeywordForm";

import BaiduVideoKeywordTable from "../../components/baiduVideo/BaiduVideoKeywordTable";

import {
    addBaiduVideoKeyword,
    deleteBaiduVideoKeyword,
    toggleBaiduVideoKeyword,
    updateBaiduVideoKeyword,
} from "../../services/baiduVideo";

import type { BaiduVideoKeyword } from "../../types/baiduVideo";

type KeywordToggleFields = {
    enabled?: boolean;
    is_enabled?: boolean;
    is_active?: boolean;
    active?: boolean;
};

export default function BaiduVideoKeywordsPage() {
    const formRef = useRef<BaiduVideoKeywordFormHandle>(null);

    const [open, setOpen] = useState(false);
    const [editing, setEditing] = useState<BaiduVideoKeyword | null>(null);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const defaultValues: BaiduVideoKeywordFormValues = editing
        ? {
              keyword: editing.keyword,
              group: editing.group,
          }
        : {
              keyword: "",
              group: "general",
          };

    function handleAdd() {
        setError(null);
        setEditing(null);
        setOpen(true);
    }

    function handleEdit(row: BaiduVideoKeyword) {
        setError(null);
        setEditing(row);
        setOpen(true);
    }

    function getErrorMessage(err: unknown): string {
        if (
            typeof err === "object" &&
            err !== null &&
            "response" in err
        ) {
            const response = (
                err as {
                    response?: {
                        data?: {
                            detail?: unknown;
                            message?: unknown;
                        };
                    };
                }
            ).response;

            const detail = response?.data?.detail;
            const message = response?.data?.message;

            if (typeof detail === "string") return detail;
            if (typeof message === "string") return message;
        }

        if (err instanceof Error) {
            return err.message;
        }

        return "Something went wrong. Please try again.";
    }

    async function handleSubmit(values: BaiduVideoKeywordFormValues) {
        setSaving(true);
        setError(null);

        try {
            const payload = {
                keyword: values.keyword.trim(),
                group: values.group,
            };

            if (!payload.keyword) {
                setError("Please enter a keyword.");
                return;
            }

            if (editing) {
                await updateBaiduVideoKeyword(editing.id, payload);
            } else {
                await addBaiduVideoKeyword(payload);
            }

            setOpen(false);
            setEditing(null);
            window.location.reload();
        } catch (err: unknown) {
            setError(getErrorMessage(err));
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete(row: BaiduVideoKeyword) {
        const confirmed = window.confirm(
            `Delete keyword "${row.keyword}"?`
        );

        if (!confirmed) return;

        setError(null);

        try {
            await deleteBaiduVideoKeyword(row.id);
            window.location.reload();
        } catch (err: unknown) {
            setError(getErrorMessage(err));
        }
    }

    async function handleToggle(row: BaiduVideoKeyword) {
        setError(null);

        try {
            const toggleFields = row as BaiduVideoKeyword & KeywordToggleFields;

            const currentEnabled =
                toggleFields.enabled ??
                toggleFields.is_enabled ??
                toggleFields.is_active ??
                toggleFields.active;

            if (typeof currentEnabled !== "boolean") {
                setError(
                    "Cannot determine this keyword's current status. " +
                    "Check the keyword API response for its enabled status field."
                );
                return;
            }

            await toggleBaiduVideoKeyword(row.id);
            window.location.reload();
        } catch (err: unknown) {
            setError(getErrorMessage(err));
        }
    }

    function handleClose() {
        if (saving) return;

        setOpen(false);
        setEditing(null);
        setError(null);
    }

    return (
        <Stack spacing={3}>
            <Stack
                direction="row"
                sx={{
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 2,
                }}
            >
                <Box>
                    <Typography variant="h4" sx={{ fontWeight: 700 }}>
                        Baidu Video Keywords
                    </Typography>

                    <Typography color="text.secondary">
                        Manage Baidu Video monitoring keywords
                    </Typography>
                </Box>

                <Button variant="contained" onClick={handleAdd}>
                    Add Keyword
                </Button>
            </Stack>

            {error && (
                <Alert
                    severity="error"
                    onClose={() => setError(null)}
                >
                    {error}
                </Alert>
            )}

            <BaiduVideoKeywordTable
                onEdit={handleEdit}
                onDelete={handleDelete}
                onToggle={handleToggle}
            />

            <Dialog
                open={open}
                onClose={handleClose}
                fullWidth
                maxWidth="sm"
            >
                <DialogTitle>
                    {editing ? "Edit Keyword" : "Add Keyword"}
                </DialogTitle>

                <DialogContent>
                    <BaiduVideoKeywordForm
                        ref={formRef}
                        defaultValues={defaultValues}
                        onValidSubmit={handleSubmit}
                    />
                </DialogContent>

                <DialogActions>
                    <Button
                        onClick={handleClose}
                        disabled={saving}
                    >
                        Cancel
                    </Button>

                    <Button
                        variant="contained"
                        disabled={saving}
                        onClick={() => formRef.current?.submit()}
                    >
                        {saving
                            ? "Saving..."
                            : editing
                                ? "Save Changes"
                                : "Add Keyword"}
                    </Button>
                </DialogActions>
            </Dialog>
        </Stack>
    );
}

