import { useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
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

import DiscordKeywordForm, {
    type DiscordKeywordFormHandle,
    type DiscordKeywordFormValues,
} from "../../components/discord/DiscordKeywordForm";

import DiscordKeywordTable from "../../components/discord/DiscordKeywordTable";

import {
    addDiscordKeyword,
    deleteDiscordKeyword,
    toggleDiscordKeyword,
    updateDiscordKeyword,
} from "../../services/discord";

import type { DiscordKeyword } from "../../types/discord";

// Backends return either `false`, `{ success: false }` or throw; treat all as failure.
function isFailure(result: unknown): boolean {
    if (result === false) return true;
    return (
        typeof result === "object" &&
        result !== null &&
        (result as { success?: unknown }).success === false
    );
}

function getErrorMessage(err: unknown): string {
    if (typeof err === "object" && err !== null && "response" in err) {
        const response = (
            err as {
                response?: {
                    data?: { detail?: unknown; message?: unknown };
                };
            }
        ).response;

        const detail = response?.data?.detail;
        const message = response?.data?.message;

        if (typeof detail === "string") return detail;
        if (Array.isArray(detail) && detail.length > 0) {
            // FastAPI 422 validation errors
            const first = detail[0] as { msg?: unknown };
            if (typeof first?.msg === "string") return first.msg;
        }
        if (typeof message === "string") return message;
    }

    if (err instanceof Error) {
        return err.message;
    }

    return "Something went wrong. Please try again.";
}

export default function DiscordKeywordsPage() {
    const formRef = useRef<DiscordKeywordFormHandle>(null);
    const queryClient = useQueryClient();

    const [open, setOpen] = useState(false);
    const [editing, setEditing] = useState<DiscordKeyword | null>(null);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    // memoised: the form resets itself whenever this object changes
    const defaultValues = useMemo<DiscordKeywordFormValues>(
        () =>
            editing
                ? { keyword: editing.keyword, group: editing.group }
                : { keyword: "", group: "general" },
        [editing]
    );

    function refresh() {
        return queryClient.invalidateQueries({
            queryKey: ["discord-keywords"],
        });
    }

    function handleAdd() {
        setError(null);
        setEditing(null);
        setOpen(true);
    }

    function handleEdit(row: DiscordKeyword) {
        setError(null);
        setEditing(row);
        setOpen(true);
    }

    async function handleSubmit(values: DiscordKeywordFormValues) {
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

            const result: unknown = editing
                ? await updateDiscordKeyword(editing.id, payload)
                : await addDiscordKeyword(payload);

            if (isFailure(result)) {
                setError(
                    editing
                        ? "Could not save the keyword (it may already exist)."
                        : "This keyword already exists."
                );
                return;
            }

            setOpen(false);
            setEditing(null);
            await refresh();
        } catch (err: unknown) {
            setError(getErrorMessage(err));
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete(row: DiscordKeyword) {
        const confirmed = window.confirm(`Delete keyword "${row.keyword}"?`);

        if (!confirmed) return;

        setError(null);

        try {
            const result: unknown = await deleteDiscordKeyword(row.id);

            if (isFailure(result)) {
                setError("Could not delete the keyword (it may no longer exist).");
            }

            await refresh();
        } catch (err: unknown) {
            setError(getErrorMessage(err));
        }
    }

    async function handleToggle(row: DiscordKeyword) {
        setError(null);

        try {
            const result: unknown = await toggleDiscordKeyword(row.id);

            if (isFailure(result)) {
                setError("Could not change the keyword state (it may no longer exist).");
            }

            await refresh();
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
                        Discord Keywords
                    </Typography>

                    <Typography color="text.secondary">
                        Manage the Discord keyword list, stored in the shared
                        database. Disabled keywords are skipped.
                    </Typography>
                </Box>

                <Button variant="contained" onClick={handleAdd}>
                    Add Keyword
                </Button>
            </Stack>

            {error && !open && (
                <Alert severity="error" onClose={() => setError(null)}>
                    {error}
                </Alert>
            )}

            <DiscordKeywordTable
                onEdit={handleEdit}
                onDelete={handleDelete}
                onToggle={handleToggle}
            />

            <Dialog open={open} onClose={handleClose} fullWidth maxWidth="sm">
                <DialogTitle>
                    {editing ? "Edit Keyword" : "Add Keyword"}
                </DialogTitle>

                <DialogContent>
                    {error && open && (
                        <Alert severity="error" sx={{ mb: 1 }}>
                            {error}
                        </Alert>
                    )}

                    <DiscordKeywordForm
                        ref={formRef}
                        defaultValues={defaultValues}
                        onValidSubmit={handleSubmit}
                    />
                </DialogContent>

                <DialogActions>
                    <Button onClick={handleClose} disabled={saving}>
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