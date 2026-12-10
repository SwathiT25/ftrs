import { Button, Stack, TextField } from "@mui/material";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import AddRoundedIcon from "@mui/icons-material/AddRounded";

import type { WechatKeyword } from "../../types/wechat";
import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import AppDialog from "../../components/common/AppDialog/AppDialog";
import PageHeader from "../../components/common/PageHeader/PageHeader";
import WechatKeywordTable from "../../components/wechat/WechatKeywordTable";
import {
    addWechatKeyword,
    updateWechatKeyword,
    deleteWechatKeyword,
    toggleWechatKeyword,
} from "../../services/wechat";

type Severity = "success" | "error" | "warning" | "info";

export default function WechatKeywordsPage() {
    const queryClient = useQueryClient();

    const [open, setOpen] = useState(false);
    const [keyword, setKeyword] = useState("");
    const [editingId, setEditingId] = useState<number | null>(null);
    const [deleteId, setDeleteId] = useState<number | null>(null);
    const [confirmOpen, setConfirmOpen] = useState(false);
    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const [snackbarOpen, setSnackbarOpen] = useState(false);
    const [snackbarMessage, setSnackbarMessage] = useState("");
    const [snackbarSeverity, setSnackbarSeverity] = useState<Severity>("success");

    function notify(message: string, severity: Severity) {
        setSnackbarMessage(message);
        setSnackbarSeverity(severity);
        setSnackbarOpen(true);
    }

    const refresh = () => queryClient.invalidateQueries({ queryKey: ["wechat-keywords"] });

    async function handleSaveKeyword() {
        const value = keyword.trim();
        if (!value) return;

        try {
            setSaving(true);
            const result =
                editingId === null
                    ? await addWechatKeyword(value)
                    : await updateWechatKeyword(editingId, value);

            if (result.success) {
                notify(
                    editingId === null
                        ? "Keyword added successfully."
                        : "Keyword updated successfully.",
                    "success",
                );
                setEditingId(null);
                setKeyword("");
                setOpen(false);
            } else {
                notify(
                    editingId === null
                        ? "Keyword already exists."
                        : "Unable to update keyword.",
                    "warning",
                );
            }
            await refresh();
        } catch {
            notify("Unable to save keyword.", "error");
        } finally {
            setSaving(false);
        }
    }

    async function handleDeleteKeyword() {
        if (deleteId === null) return;
        try {
            setDeleting(true);
            const result = await deleteWechatKeyword(deleteId);
            if (result.success) {
                notify("Keyword deleted successfully.", "success");
                await refresh();
            } else {
                notify("Unable to delete keyword.", "warning");
            }
        } catch {
            notify("Unable to delete keyword.", "error");
        } finally {
            setDeleting(false);
            setDeleteId(null);
            setConfirmOpen(false);
        }
    }

    async function handleToggleKeyword(row: WechatKeyword) {
        try {
            await toggleWechatKeyword(row.id);
            await refresh();
        } catch {
            notify("Unable to update keyword status.", "error");
        }
    }

    return (
        <Stack spacing={3}>
            <PageHeader
                title="Keywords"
                subtitle="Manage monitored WeChat search keywords"
                actions={
                    <Button
                        variant="contained"
                        startIcon={<AddRoundedIcon />}
                        onClick={() => setOpen(true)}
                    >
                        Add Keyword
                    </Button>
                }
            />

            <WechatKeywordTable
                onEdit={(row) => {
                    setEditingId(row.id);
                    setKeyword(row.keyword);
                    setOpen(true);
                }}
                onDelete={(row) => {
                    setDeleteId(row.id);
                    setConfirmOpen(true);
                }}
                onToggle={handleToggleKeyword}
            />

            <AppDialog
                open={open}
                title={editingId === null ? "Add Keyword" : "Edit Keyword"}
                submitText={editingId === null ? "Add" : "Save Changes"}
                onClose={() => {
                    setOpen(false);
                    setKeyword("");
                    setEditingId(null);
                }}
                onSubmit={handleSaveKeyword}
                loading={saving}
                submitDisabled={saving}
            >
                <TextField
                    label="Keyword"
                    fullWidth
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                />
            </AppDialog>

            <ConfirmDialog
                open={confirmOpen}
                title="Delete Keyword"
                message="Are you sure you want to delete this keyword?"
                onCancel={() => {
                    setConfirmOpen(false);
                    setDeleteId(null);
                }}
                onConfirm={handleDeleteKeyword}
                loading={deleting}
            />

            <AppSnackbar
                open={snackbarOpen}
                message={snackbarMessage}
                severity={snackbarSeverity}
                onClose={() => setSnackbarOpen(false)}
            />
        </Stack>
    );
}
