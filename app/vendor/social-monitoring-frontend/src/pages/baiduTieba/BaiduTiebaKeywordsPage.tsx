import { useMemo, useRef, useState } from "react";

import { Button, Stack } from "@mui/material";
import AddRoundedIcon from "@mui/icons-material/AddRounded";
import { useQueryClient } from "@tanstack/react-query";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import AppDialog from "../../components/common/AppDialog/AppDialog";
import PageHeader from "../../components/common/PageHeader/PageHeader";

import BaiduTiebaKeywordTable from "../../components/baiduTieba/BaiduTiebaKeywordTable";
import BaiduTiebaKeywordForm, {
    type BaiduTiebaKeywordFormHandle,
    type BaiduTiebaKeywordFormValues,
} from "../../components/baiduTieba/BaiduTiebaKeywordForm";

import {
    addBaiduTiebaKeyword,
    updateBaiduTiebaKeyword,
    deleteBaiduTiebaKeyword,
    toggleBaiduTiebaKeyword,
} from "../../services/baiduTieba";
import type { BaiduTiebaKeyword } from "../../types/baiduTieba";

const emptyValues: BaiduTiebaKeywordFormValues = {
    keyword: "",
    group: "general",
};

const QUERY_KEY = ["baidu-tieba-keywords"];

export default function BaiduTiebaKeywordsPage() {
    const [open, setOpen] = useState(false);
    const [confirmOpen, setConfirmOpen] = useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);
    const [snackbarMessage, setSnackbarMessage] = useState("");
    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selected, setSelected] =
        useState<BaiduTiebaKeyword | null>(null);

    const [deleteId, setDeleteId] =
        useState<number | null>(null);

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const queryClient = useQueryClient();

    const formRef =
        useRef<BaiduTiebaKeywordFormHandle>(null);

    const defaultValues =
        useMemo<BaiduTiebaKeywordFormValues>(
            () =>
                selected
                    ? {
                        keyword: selected.keyword,
                        group: selected.group,
                    }
                    : emptyValues,
            [selected],
        );

    function notify(
        severity: typeof snackbarSeverity,
        message: string,
    ) {
        setSnackbarSeverity(severity);
        setSnackbarMessage(message);
        setSnackbarOpen(true);
    }

    async function handleSave(
        values: BaiduTiebaKeywordFormValues,
    ) {
        try {
            setSaving(true);

            const result =
                selected === null
                    ? await addBaiduTiebaKeyword(
                        values.keyword,
                        values.group,
                    )
                    : await updateBaiduTiebaKeyword(
                        selected.id,
                        values.keyword,
                        values.group,
                    );

            if (result.success) {
                notify(
                    "success",
                    selected === null
                        ? "Keyword added successfully."
                        : "Keyword updated successfully.",
                );
            } else {
                notify(
                    "warning",
                    selected === null
                        ? "Keyword already exists."
                        : "Unable to update keyword.",
                );
            }

            await queryClient.invalidateQueries({
                queryKey: QUERY_KEY,
            });

            setSelected(null);
            setOpen(false);
        } catch {
            notify("error", "Unable to save keyword.");
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete() {
        if (deleteId === null) return;

        try {
            setDeleting(true);

            const result =
                await deleteBaiduTiebaKeyword(deleteId);

            if (result.success) {
                notify(
                    "success",
                    "Keyword deleted successfully.",
                );

                await queryClient.invalidateQueries({
                    queryKey: QUERY_KEY,
                });
            } else {
                notify(
                    "warning",
                    "Unable to delete keyword.",
                );
            }
        } catch {
            notify("error", "Unable to delete keyword.");
        } finally {
            setDeleting(false);
            setDeleteId(null);
            setConfirmOpen(false);
        }
    }

    async function handleToggle(
        row: BaiduTiebaKeyword,
    ) {
        try {
            await toggleBaiduTiebaKeyword(
                row.id,
                !row.enabled,
            );

            await queryClient.invalidateQueries({
                queryKey: QUERY_KEY,
            });
        } catch {
            notify(
                "error",
                "Unable to update keyword.",
            );
        }
    }

    return (
        <Stack spacing={3}>
            <PageHeader
                title="Keywords"
                subtitle="Manage monitored Baidu Tieba keywords. Enabled keywords are all sent to the scraper on every run."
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

            <BaiduTiebaKeywordTable
                onEdit={(row) => {
                    setSelected(row);
                    setOpen(true);
                }}
                onDelete={(row) => {
                    setDeleteId(row.id);
                    setConfirmOpen(true);
                }}
                onToggle={handleToggle}
            />

            <AppDialog
                open={open}
                title={
                    selected === null
                        ? "Add Keyword"
                        : "Edit Keyword"
                }
                submitText={
                    selected === null
                        ? "Add"
                        : "Save Changes"
                }
                onClose={() => {
                    setOpen(false);
                    setSelected(null);
                }}
                onSubmit={() =>
                    formRef.current?.submit()
                }
                loading={saving}
                submitDisabled={saving}
            >
                <BaiduTiebaKeywordForm
                    ref={formRef}
                    defaultValues={defaultValues}
                    onValidSubmit={handleSave}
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
                onConfirm={handleDelete}
                loading={deleting}
            />

            <AppSnackbar
                open={snackbarOpen}
                message={snackbarMessage}
                severity={snackbarSeverity}
                onClose={() =>
                    setSnackbarOpen(false)
                }
            />
        </Stack>
    );
}