import {

    Button,

    Stack,
    TextField,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import type { Keyword } from "../../types/keyword";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import { useState } from "react";
import {
    addHashtag,
    updateHashtag,
    deleteHashtag,
    toggleHashtag,
} from "../../services/mastodonHashtags";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import MastodonHashtagTable from "../../components/keywords/MastodonHashtagTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function MastodonHashtagsPage() {

    const [open, setOpen] = useState(false);
    const [keyword, setKeyword] = useState("");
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

    async function handleSaveHashtag() {

        const value = keyword.trim();

        if (!value) {

            return;

        }

        try {

            setSaving(true);

            let result;

            if (editingId === null) {

                result = await addHashtag(value);

            }
            else {

                result = await updateHashtag(

                    editingId,

                    value,

                );

            }

            if (result.success) {

                setSnackbarSeverity("success");

                setSnackbarMessage(

                    editingId === null
                        ? "Hashtag added successfully."
                        : "Hashtag updated successfully."

                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(

                    editingId === null
                        ? "Hashtag already exists."
                        : "Unable to update hashtag."

                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["mastodon-hashtags"],
            });

            setEditingId(null);

            setKeyword("");

            setOpen(false);

            setSaving(false);


        }

        catch (error) {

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

                queryKey: ["mastodon-hashtags"],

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

            queryKey: ["mastodon-hashtags"],

        });

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Hashtags"

                subtitle="Manage monitored Mastodon hashtags"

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

            <MastodonHashtagTable

                onEdit={(row) => {

                    setEditingId(row.id);

                    setKeyword(row.keyword);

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
                    editingId === null
                        ? "Add Hashtag"
                        : "Edit Hashtag"
                }
                submitText={
                    editingId === null
                        ? "Add"
                        : "Save Changes"
                }

                onClose={() => {

                    setOpen(false);

                    setKeyword("");

                    setEditingId(null);

                }}
                onSubmit={handleSaveHashtag}

                loading={saving}

                submitDisabled={saving}

            >

                <TextField

                    label="Hashtag"

                    fullWidth

                    value={keyword}

                    onChange={(e) => setKeyword(e.target.value)}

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
