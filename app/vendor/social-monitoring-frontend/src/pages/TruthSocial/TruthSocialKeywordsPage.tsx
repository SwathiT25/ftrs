import {

    Button,

    Stack,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import { useMemo, useRef, useState } from "react";

import type { TruthSocialKeyword } from "../../types/truthsocialPipeline";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import {
    addKeyword,
    updateKeyword,
    deleteKeyword,
    toggleKeyword,
} from "../../services/truthsocialKeywords";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import TruthSocialKeywordTable from "../../components/keywords/TruthSocialKeywordTable";

import TruthSocialKeywordForm, {
    type TruthSocialKeywordFormHandle,
    type TruthSocialKeywordFormValues,
} from "../../components/keywords/TruthSocialKeywordForm";

import PageHeader from "../../components/common/PageHeader/PageHeader";

const emptyValues: TruthSocialKeywordFormValues = {

    keyword: "",

    variants: "",

};

export default function TruthSocialKeywordsPage() {

    const [open, setOpen] = useState(false);

    const [confirmOpen, setConfirmOpen] =
        useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);

    const [snackbarMessage, setSnackbarMessage] = useState("");

    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selectedKeyword, setSelectedKeyword] =
        useState<TruthSocialKeyword | null>(null);

    const [deleteId, setDeleteId] =
        useState<string | null>(null);

    const queryClient = useQueryClient();

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const formRef = useRef<TruthSocialKeywordFormHandle>(null);

    const editDefaultValues = useMemo<TruthSocialKeywordFormValues>(() => {

        if (!selectedKeyword) {

            return emptyValues;

        }

        return {

            keyword: selectedKeyword.keyword,

            variants: (selectedKeyword.variants ?? []).join(", "),

        };

    }, [selectedKeyword]);

    async function handleSaveKeyword(values: TruthSocialKeywordFormValues) {

        try {

            setSaving(true);

            const variantList = values.variants
                .split(",")
                .map((v) => v.trim())
                .filter(Boolean);

            const result = selectedKeyword === null
                ? await addKeyword(values.keyword, variantList)
                : await updateKeyword(selectedKeyword.id, values.keyword, variantList);

            if (result.success) {

                setSnackbarSeverity("success");

                setSnackbarMessage(
                    selectedKeyword === null
                        ? "Topic added successfully."
                        : "Topic updated successfully."
                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(
                    selectedKeyword === null
                        ? "Topic already exists."
                        : "Unable to update topic."
                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["truthsocial-keywords"],
            });

            setSelectedKeyword(null);

            setOpen(false);

            setSaving(false);

        }

        catch {

            setSaving(false);

            setSnackbarSeverity("error");

            setSnackbarMessage("Unable to save topic.");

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

                "Topic deleted successfully."

            );

            await queryClient.invalidateQueries({

                queryKey: ["truthsocial-keywords"],

            });

            setDeleting(false);

        }

        setDeleteId(null);

        setConfirmOpen(false);

        setSnackbarOpen(true);

    }

    async function handleToggleKeyword(
        row: TruthSocialKeyword,
    ) {

        await toggleKeyword(

            row.id

        );

        await queryClient.invalidateQueries({

            queryKey: ["truthsocial-keywords"],

        });

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Keywords"

                subtitle="Manage monitored Truth Social topics"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => setOpen(true)}

                    >

                        Add Topic

                    </Button>

                }

            />

            <TruthSocialKeywordTable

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
                        ? "Add Topic"
                        : "Edit Topic"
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

                <TruthSocialKeywordForm

                    ref={formRef}

                    defaultValues={editDefaultValues}

                    onValidSubmit={handleSaveKeyword}

                />

            </AppDialog>

            <ConfirmDialog

                open={confirmOpen}

                title="Delete Topic"

                message="Are you sure you want to delete this topic?"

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
