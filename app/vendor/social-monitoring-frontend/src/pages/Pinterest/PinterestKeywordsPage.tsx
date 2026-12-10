import {

    Button,

    Stack,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import { useMemo, useRef, useState } from "react";

import type { PinterestKeyword } from "../../types/pinterestPipeline";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import {
    addKeyword,
    updateKeyword,
    deleteKeyword,
    toggleKeyword,
} from "../../services/pinterestKeywords";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import PinterestKeywordTable from "../../components/keywords/PinterestKeywordTable";

import KeywordForm, {
    type KeywordFormHandle,
    type KeywordFormValues,
} from "../../components/keywords/KeywordForm";

import PageHeader from "../../components/common/PageHeader/PageHeader";

const emptyValues: KeywordFormValues = {

    keyword: "",

};

export default function PinterestKeywordsPage() {

    const [open, setOpen] = useState(false);

    const [confirmOpen, setConfirmOpen] =
        useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);

    const [snackbarMessage, setSnackbarMessage] = useState("");

    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selectedKeyword, setSelectedKeyword] =
        useState<PinterestKeyword | null>(null);

    const [deleteId, setDeleteId] =
        useState<number | null>(null);

    const queryClient = useQueryClient();

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const formRef = useRef<KeywordFormHandle>(null);

    const editDefaultValues = useMemo<KeywordFormValues>(() => {

        if (!selectedKeyword) {

            return emptyValues;

        }

        return {

            keyword: selectedKeyword.keyword,

        };

    }, [selectedKeyword]);

    async function handleSaveKeyword(values: KeywordFormValues) {

        try {

            setSaving(true);

            const result = selectedKeyword === null
                ? await addKeyword(values.keyword)
                : await updateKeyword(selectedKeyword.id, values.keyword);

            if (result.success) {

                setSnackbarSeverity("success");

                setSnackbarMessage(
                    selectedKeyword === null
                        ? "Keyword added successfully."
                        : "Keyword updated successfully."
                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(
                    selectedKeyword === null
                        ? "Keyword already exists."
                        : "Unable to update keyword."
                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["pinterest-keywords"],
            });

            setSelectedKeyword(null);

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

                queryKey: ["pinterest-keywords"],

            });

            setDeleting(false);

        }

        setDeleteId(null);

        setConfirmOpen(false);

        setSnackbarOpen(true);

    }

    async function handleToggleKeyword(
        row: PinterestKeyword,
    ) {

        try {

            await toggleKeyword(

                row.id

            );

            setSnackbarSeverity("success");

            setSnackbarMessage(

                "Keyword updated successfully."

            );

            await queryClient.invalidateQueries({

                queryKey: ["pinterest-keywords"],

            });

            setSnackbarOpen(true);

        }

        catch {

            setSnackbarSeverity("error");

            setSnackbarMessage("Unable to update keyword.");

            setSnackbarOpen(true);

        }

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Keywords"

                subtitle="Manage monitored Pinterest search keywords"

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

            <PinterestKeywordTable

                onEdit={(row) => {

                    setSelectedKeyword(row);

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
                    selectedKeyword === null
                        ? "Add Keyword"
                        : "Edit Keyword"
                }
                submitText={
                    selectedKeyword === null
                        ? "Add"
                        : "Save Changes"
                }

                onClose={() => {

                    setOpen(false);

                    setSelectedKeyword(null);

                }}
                onSubmit={() => formRef.current?.submit()}

                loading={saving}

                submitDisabled={saving}

            >

                <KeywordForm

                    ref={formRef}

                    defaultValues={editDefaultValues}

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
