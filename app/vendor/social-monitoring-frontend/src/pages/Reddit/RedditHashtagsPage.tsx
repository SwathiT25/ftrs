import {

    Button,

    Stack,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import { useMemo, useRef, useState } from "react";

import type { RedditHashtag } from "../../types/redditPipeline";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import {
    createHashtag,
    updateHashtag,
    deleteHashtag,
    toggleHashtag,
} from "../../services/redditHashtags";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import RedditHashtagTable from "../../components/channels/RedditHashtagTable";

import HashtagForm, {
    type HashtagFormHandle,
    type HashtagFormValues,
} from "../../components/keywords/HashtagForm";

import PageHeader from "../../components/common/PageHeader/PageHeader";

const emptyValues: HashtagFormValues = {

    hashtag: "",

};

export default function RedditHashtagsPage() {

    const [open, setOpen] = useState(false);

    const [confirmOpen, setConfirmOpen] =
        useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);

    const [snackbarMessage, setSnackbarMessage] = useState("");

    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selectedHashtag, setSelectedHashtag] =
        useState<RedditHashtag | null>(null);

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

            hashtag: selectedHashtag.hashtag,

        };

    }, [selectedHashtag]);

    async function handleSaveHashtag(values: HashtagFormValues) {

        try {

            setSaving(true);

            const response = selectedHashtag === null
                ? await createHashtag(values.hashtag)
                : await updateHashtag(selectedHashtag.id, values.hashtag);

            const result = response.data;

            if (result.success !== false) {

                setSnackbarSeverity("success");

                setSnackbarMessage(
                    selectedHashtag === null
                        ? "Subreddit added successfully."
                        : "Subreddit updated successfully."
                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(
                    selectedHashtag === null
                        ? "Subreddit already exists."
                        : "Unable to update subreddit."
                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["reddit-hashtags"],
            });

            setSelectedHashtag(null);

            setOpen(false);

            setSaving(false);

        }

        catch {

            setSaving(false);

            setSnackbarSeverity("error");

            setSnackbarMessage("Unable to save subreddit.");

            setSnackbarOpen(true);

        }

    }

    async function handleDeleteHashtag() {

        if (deleteId === null) {

            return;

        }

        setDeleting(true);

        await deleteHashtag(

            deleteId

        );

        setSnackbarSeverity("success");

        setSnackbarMessage(

            "Subreddit deleted successfully."

        );

        await queryClient.invalidateQueries({

            queryKey: ["reddit-hashtags"],

        });

        setDeleting(false);

        setDeleteId(null);

        setConfirmOpen(false);

        setSnackbarOpen(true);

    }

    async function handleToggleHashtag(
        row: RedditHashtag,
    ) {

        await toggleHashtag(

            row.id

        );

        await queryClient.invalidateQueries({

            queryKey: ["reddit-hashtags"],

        });

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Hashtags"

                subtitle="Manage subreddits used to scope Reddit keyword search"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => setOpen(true)}

                    >

                        Add Subreddit

                    </Button>

                }

            />

            <RedditHashtagTable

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
                        ? "Add Subreddit"
                        : "Edit Subreddit"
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

                    label="Subreddit Name"

                />

            </AppDialog>

            <ConfirmDialog

                open={confirmOpen}

                title="Delete Subreddit"

                message="Are you sure you want to delete this subreddit?"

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
