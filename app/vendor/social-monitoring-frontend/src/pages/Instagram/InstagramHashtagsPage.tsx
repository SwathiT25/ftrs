import {

    Button,

    Stack,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import { useMemo, useRef, useState } from "react";

import type { Keyword } from "../../types/keyword";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import {
    addHashtag,
    updateHashtag,
    deleteHashtag,
    toggleHashtag,
} from "../../services/instagramHashtags";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import InstagramHashtagTable from "../../components/keywords/InstagramHashtagTable";

import HashtagForm, {
    type HashtagFormHandle,
    type HashtagFormValues,
} from "../../components/keywords/HashtagForm";

import PageHeader from "../../components/common/PageHeader/PageHeader";

const emptyValues: HashtagFormValues = {

    hashtag: "",

};

export default function InstagramHashtagsPage() {

    const [open, setOpen] = useState(false);

    const [confirmOpen, setConfirmOpen] =
        useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);

    const [snackbarMessage, setSnackbarMessage] = useState("");

    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selectedHashtag, setSelectedHashtag] =
        useState<Keyword | null>(null);

    const [deleteId, setDeleteId] =
        useState<number | null>(null);

    const queryClient = useQueryClient();

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const formRef = useRef<HashtagFormHandle>(null);

    const editDefaultValues = useMemo<HashtagFormValues>(() => {

        if (!selectedHashtag) {

            return emptyValues;

        }

        return {

            hashtag: selectedHashtag.keyword,

        };

    }, [selectedHashtag]);

    async function handleSaveHashtag(values: HashtagFormValues) {

        try {

            setSaving(true);

            const result = selectedHashtag === null
                ? await addHashtag(values.hashtag)
                : await updateHashtag(selectedHashtag.id, values.hashtag);

            if (result.success) {

                setSnackbarSeverity("success");

                setSnackbarMessage(
                    selectedHashtag === null
                        ? "Hashtag added successfully."
                        : "Hashtag updated successfully."
                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(
                    selectedHashtag === null
                        ? "Hashtag already exists."
                        : "Unable to update hashtag."
                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["instagram-hashtags"],
            });

            setSelectedHashtag(null);

            setOpen(false);

            setSaving(false);

        }

        catch {

            setSaving(false);

            setSnackbarSeverity("error");

            setSnackbarMessage("Unable to save hashtag.");

            setSnackbarOpen(true);

        }

    }

    async function handleDeleteHashtag() {

        if (deleteId === null) {

            return;

        }

        setDeleting(true);

        const result = await deleteHashtag(

            deleteId

        );

        if (result.success) {

            setSnackbarSeverity("success");

            setSnackbarMessage(

                "Hashtag deleted successfully."

            );

            await queryClient.invalidateQueries({

                queryKey: ["instagram-hashtags"],

            });

            setDeleting(false);

        }

        setDeleteId(null);

        setConfirmOpen(false);

        setSnackbarOpen(true);

    }

    async function handleToggleHashtag(
        row: Keyword,
    ) {

        await toggleHashtag(

            row.id

        );

        await queryClient.invalidateQueries({

            queryKey: ["instagram-hashtags"],

        });

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Hashtags"

                subtitle="Manage monitored Instagram hashtags"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => setOpen(true)}

                    >

                        Add Hashtag

                    </Button>

                }

            />

            <InstagramHashtagTable

                onEdit={(row) => {

                    setSelectedHashtag(row);

                    setOpen(true);

                }}

                onDelete={(row) => {

                    setDeleteId(row.id);

                    setConfirmOpen(true);

                }}

                onToggle={handleToggleHashtag}

            />

            <AppDialog

                open={open}

                title={
                    selectedHashtag === null
                        ? "Add Hashtag"
                        : "Edit Hashtag"
                }
                submitText={
                    selectedHashtag === null
                        ? "Add"
                        : "Save Changes"
                }

                onClose={() => {

                    setOpen(false);

                    setSelectedHashtag(null);

                }}
                onSubmit={() => formRef.current?.submit()}

                loading={saving}

                submitDisabled={saving}

            >

                <HashtagForm

                    ref={formRef}

                    defaultValues={editDefaultValues}

                    onValidSubmit={handleSaveHashtag}

                />

            </AppDialog>

            <ConfirmDialog

                open={confirmOpen}

                title="Delete Hashtag"

                message="Are you sure you want to delete this hashtag?"

                onCancel={() => {

                    setConfirmOpen(false);

                    setDeleteId(null);

                }}

                onConfirm={handleDeleteHashtag}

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
