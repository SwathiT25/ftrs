import {

    Button,

    Stack,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import type { Keyword } from "../../types/keyword";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import { useMemo, useRef, useState } from "react";
import {
    addKeyword,
    updateKeyword,
    deleteKeyword,
    toggleKeyword,
} from "../../services/snapchatKeywords";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import SnapchatKeywordTable from "../../components/keywords/SnapchatKeywordTable";
import KeywordForm, {
    type KeywordFormHandle,
    type KeywordFormValues,
} from "../../components/keywords/KeywordForm";

import PageHeader from "../../components/common/PageHeader/PageHeader";

const emptyValues: KeywordFormValues = {

    keyword: "",

};

export default function SnapchatKeywordsPage() {

    const [open, setOpen] = useState(false);
    const [editingId, setEditingId] =
        useState<number | null>(null);
    const [deleteId, setDeleteId] =
        useState<number | null>(null);

    const [confirmOpen, setConfirmOpen] =
        useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);

    const [snackbarMessage, setSnackbarMessage] = useState("");

    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");
    const queryClient = useQueryClient();

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const formRef = useRef<KeywordFormHandle>(null);

    const [editValues, setEditValues] = useState<KeywordFormValues>(emptyValues);

    const defaultValues = useMemo<KeywordFormValues>(() => {

        return editingId === null ? emptyValues : editValues;

    }, [editingId, editValues]);

    async function handleSaveKeyword(values: KeywordFormValues) {

        const value = values.keyword.trim();

        try {

            setSaving(true);

            let result;

            if (editingId === null) {

                result = await addKeyword(value);

            }
            else {

                result = await updateKeyword(

                    editingId,

                    value,

                );

            }

            if (result.success) {

                setSnackbarSeverity("success");

                setSnackbarMessage(

                    editingId === null
                        ? "Keyword added successfully."
                        : "Keyword updated successfully."

                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(

                    editingId === null
                        ? "Keyword already exists."
                        : "Unable to update keyword."

                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["snapchat-keywords"],
            });

            setEditingId(null);

            setOpen(false);

            setSaving(false);

        }

        catch {

            setSaving(false);

            setSnackbarSeverity("error");

            setSnackbarMessage("Unable to save keyword.");

            setSnackbarOpen(true);

        }

    }

    async function handleDeleteKeyword() {

        if (deleteId === null) {

            return;

        }

        setDeleting(true);

        const result = await deleteKeyword(

            deleteId

        );

        if (result.success) {

            setSnackbarSeverity("success");

            setSnackbarMessage(

                "Keyword deleted successfully."

            );

            await queryClient.invalidateQueries({

                queryKey: ["snapchat-keywords"],

            });

            setDeleting(false);

        }

        setDeleteId(null);

        setConfirmOpen(false);

        setSnackbarOpen(true);

    }

    async function handleToggleKeyword(
        row: Keyword,
    ) {

        await toggleKeyword(

            row.id

        );

        await queryClient.invalidateQueries({

            queryKey: ["snapchat-keywords"],

        });

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Keywords"

                subtitle="Manage monitored Snapchat keywords"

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

            <SnapchatKeywordTable

                onEdit={(row) => {

                    setEditingId(row.id);

                    setEditValues({ keyword: row.keyword });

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

                title={
                    editingId === null
                        ? "Add Keyword"
                        : "Edit Keyword"
                }
                submitText={
                    editingId === null
                        ? "Add"
                        : "Save Changes"
                }

                onClose={() => {

                    setOpen(false);

                    setEditingId(null);

                }}
                onSubmit={() => formRef.current?.submit()}

                loading={saving}

            >

                <KeywordForm

                    ref={formRef}

                    defaultValues={defaultValues}

                    onValidSubmit={handleSaveKeyword}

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
