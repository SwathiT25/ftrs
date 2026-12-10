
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

import BaiduImageKeywordForm, {
    type BaiduImageKeywordFormHandle,
    type BaiduImageKeywordFormValues,
} from "../../components/baiduImage/BaiduImageKeywordForm";

import BaiduImageKeywordTable from "../../components/baiduImage/BaiduImageKeywordTable";

import {
    addBaiduImageKeyword,
    deleteBaiduImageKeyword,
    toggleBaiduImageKeyword,
    updateBaiduImageKeyword,
} from "../../services/baiduImage";

import type { BaiduImageKeyword } from "../../types/baiduImage";

export default function BaiduImageKeywordsPage() {
    const formRef = useRef<BaiduImageKeywordFormHandle>(null);

    const [open, setOpen] = useState(false);
    const [editing, setEditing] = useState<BaiduImageKeyword | null>(null);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const defaultValues: BaiduImageKeywordFormValues = editing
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

    function handleEdit(row: BaiduImageKeyword) {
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

    async function handleSubmit(values: BaiduImageKeywordFormValues) {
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
                await updateBaiduImageKeyword(editing.id, payload);
            } else {
                await addBaiduImageKeyword(payload);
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

    async function handleDelete(row: BaiduImageKeyword) {
        const confirmed = window.confirm(
            `Delete keyword "${row.keyword}"?`
        );

        if (!confirmed) return;

        setError(null);

        try {
            await deleteBaiduImageKeyword(row.id);
            window.location.reload();
        } catch (err: unknown) {
            setError(getErrorMessage(err));
        }
    }

    async function handleToggle(row: BaiduImageKeyword) {
        setError(null);

        try {
            // PATCH /platforms/baidu-image/keywords/{id}/toggle flips enabled server-side.
            await toggleBaiduImageKeyword(row.id);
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
                        Baidu Image Keywords
                    </Typography>

                    <Typography color="text.secondary">
                        Manage Baidu Image monitoring keywords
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

            <BaiduImageKeywordTable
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
                    <BaiduImageKeywordForm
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

